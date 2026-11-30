"""The only place Kerno talks to the network (stdlib ``urllib`` + ``ssl``), for OpenAI-compatible ``/chat/completions`` endpoints.

Order for every request: provider/key check -> redaction of every text part -> input ceiling -> cost fuse (a reservation row is written first) ->
ONE POST (45 s, no redirects, no retry here; only ``scout`` may ask once more) -> the reservation row becomes the real usage. File blacklisting happens where files are collected
(``context.blocked``), before anything reaches this module. The API key is never printed, logged or stored. Only an
UNUSABLE reply is kept (redacted, the latest one, ``<KERNO_HOME>/last_bad_reply.txt``) for diagnosis.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from typing import Optional
from urllib.parse import urlsplit

from kerno import config, db, envfile, platform_io, project
from kerno.llm import pricing
from kerno.shield import redactor

# The capability contract: what each provider may be sent and what it costs. ``off`` never opens a connection.
def _capability(base_url, key_name, *, thinking=False, vision=True, local_free=False, json_mode=False):
    return {"base_url": base_url, "key_name": key_name, "supports_thinking": thinking, "supports_vision": vision, "requires_api_key": bool(key_name),
            "is_local_free": local_free, "supports_json_mode": json_mode}


PROVIDER_CAPABILITIES = {
    "deepseek": _capability("https://api.deepseek.com", "DEEPSEEK_API_KEY", thinking=True, json_mode=True),
    "openai": _capability("https://api.openai.com/v1", "OPENAI_API_KEY", json_mode=True),
    "openrouter": _capability("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "ollama": _capability("http://127.0.0.1:11434/v1/chat/completions", "", local_free=True),
    "off": _capability("", "", vision=False),
}
TIMEOUT = 45
MAX_REPLY_BYTES = 4 * 1024 * 1024
DAILY_CAP = 0.08
MONTHLY_CAP = 2.50
MAX_INPUT_CHARS = 180_000
LOOPBACK = ("127.0.0.1", "localhost", "::1")


class LLMError(Exception):
    """A one-line, secret-free message for the user."""


class NotConfigured(LLMError):
    pass


class Capped(LLMError):
    pass


DRY_RUN = False                      # set by the CLI for --dry-run: build the request, report it, send nothing


class DryRun(LLMError):
    def __init__(self, info: dict):
        super().__init__("dry run")
        self.info = info


class RepoDenied(LLMError):
    """This repository has not been allowed to use an external model. Nothing was sent."""


def check_repository(settings, specialist: str, model: str, cwds=(None,)) -> None:
    """Raise ``RepoDenied`` (and leave a ``repo_denied`` row) unless every involved repository allows external models. Local models are exempt."""
    if settings.free:
        return
    from kerno.llm import policy
    for cwd in cwds:
        owner = project.resolve(cwd)
        if policy.get(owner.repo_id)["allowed"]:
            continue
        conn = db.connect()
        try:
            _insert(conn, settings, specialist, model, 0.0, "repo_denied", time.time())
        finally:
            conn.close()
        raise RepoDenied("external LLM use is DENIED for repository %s (default); nothing was sent. If you, the user, accept sending its content to %s, "
                         "run in that repository: kerno llm allow" % (owner.label, settings.provider))


class BadReply(LLMError):
    """The provider answered, but not with a usable JSON object. Carries what is needed to diagnose (and, for scout, retry) it."""

    def __init__(self, message: str, *, reason: str = "", raw: str = "", finish: str = "", status: int = 200, usd: float = 0.0):
        super().__init__(message)
        self.reason, self.raw, self.finish, self.status, self.usd = reason or message, raw, finish, status, usd


class Settings:
    def __init__(self, env: Optional[dict] = None):
        env = envfile.load() if env is None else env

        def value(key: str) -> str:
            return str(env.get(key) or "").strip()

        provider = value("KERNO_LLM_PROVIDER").lower() or ("deepseek" if value("DEEPSEEK_API_KEY") else "off")
        self.provider = provider
        self.capabilities = PROVIDER_CAPABILITIES.get(provider, PROVIDER_CAPABILITIES["off"])
        key_name = self.capabilities["key_name"]
        self.key_name = key_name
        self.key = value(key_name) if key_name else ""
        self.base_url = (value("KERNO_LLM_BASE_URL") or self.capabilities["base_url"]).rstrip("/")
        fallback = "deepseek-flash" if provider == "deepseek" else ""
        self.model = value("KERNO_LLM_MODEL") or fallback
        self.vision_model = value("KERNO_LLM_VISION_MODEL") or fallback or self.model
        self.thinking = value("KERNO_LLM_THINKING").lower() or "auto"
        self.daily_cap = self._number(value("KERNO_LLM_DAILY_CAP_USD"), DAILY_CAP)
        self.monthly_cap = self._number(value("KERNO_LLM_MONTHLY_CAP_USD"), MONTHLY_CAP)
        self.max_input = int(self._number(value("KERNO_LLM_MAX_INPUT_CHARS"), MAX_INPUT_CHARS))

    @property
    def endpoint(self) -> str:
        return self.base_url if self.base_url.endswith("/chat/completions") else self.base_url + "/chat/completions"

    @property
    def free(self) -> bool:
        """A model on this machine: no key, no cost, so the paid-spend fuse does not apply."""
        return self.capabilities["is_local_free"] and urlsplit(self.base_url).hostname in LOOPBACK

    @staticmethod
    def _number(text: str, default: float) -> float:
        try:
            number = float(text) if text else default
        except ValueError:
            return default
        return number if 0 <= number < 1e12 else default

    def require(self) -> "Settings":
        """Raise ``NotConfigured`` with the one line that fixes it; no network happens before this passes."""
        if DRY_RUN:                  # nothing will be sent: show what WOULD go to the default provider
            if self.provider not in PROVIDER_CAPABILITIES or self.provider == "off":
                self.provider, self.capabilities = "deepseek", PROVIDER_CAPABILITIES["deepseek"]
                self.base_url = self.capabilities["base_url"]
            self.model = self.model or "deepseek-flash"
            self.vision_model = self.vision_model or self.model
            return self
        hint = "set KERNO_LLM_PROVIDER=deepseek and DEEPSEEK_API_KEY=... in ~/.kerno/.env (see .env.example); the Kerno core works without it."
        if self.provider == "off":
            raise NotConfigured("LLM specialists are off: " + hint)
        if self.provider not in PROVIDER_CAPABILITIES:
            raise NotConfigured("unknown KERNO_LLM_PROVIDER %r (deepseek|openai|openrouter|ollama|off)" % self.provider)
        if self.key_name and not self.key:
            raise NotConfigured("%s is missing: add %s=... to ~/.kerno/.env (see .env.example)." % (self.key_name, self.key_name))
        if not self.model:
            raise NotConfigured("set KERNO_LLM_MODEL for provider %s in ~/.kerno/.env." % self.provider)
        parts = urlsplit(self.base_url)
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOOPBACK):
            raise NotConfigured("KERNO_LLM_BASE_URL must be https (plain http is accepted only for localhost): the key would travel unencrypted.")
        return self


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None                      # following a redirect would send the Authorization header somewhere else


def _opener(url: str):
    handlers = [_NoRedirect()]
    if urlsplit(url).hostname in LOOPBACK:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _clean_error(text: str, settings: Settings) -> str:
    if settings.key:
        text = text.replace(settings.key, "***")
    return " ".join(redactor.redact(text).split())[:300]


def spent(conn, day: str, month: str):
    today = conn.execute("SELECT COALESCE(SUM(estimated_usd),0) FROM llm_usage WHERE utc_day=?", (day,)).fetchone()[0]
    monthly = conn.execute("SELECT COALESCE(SUM(estimated_usd),0) FROM llm_usage WHERE utc_month=?", (month,)).fetchone()[0]
    return today, monthly


def _insert(conn, settings: Settings, specialist: str, model: str, usd: float, status: str, now: float) -> int:
    stamp = time.gmtime(now)
    return conn.execute("INSERT INTO llm_usage(repo_id, created_at, utc_day, utc_month, provider, model, specialist, estimated_usd, status) VALUES (?,?,?,?,?,?,?,?,?)",
                        (project.resolve().repo_id, now, time.strftime("%Y-%m-%d", stamp), time.strftime("%Y-%m", stamp), settings.provider, model,
                         specialist, usd, status)).lastrowid


def _reserve(settings: Settings, specialist: str, model: str, reserve_usd: float) -> int:
    """Atomic check-and-reserve: two parallel processes cannot both slip under the cap."""
    now = time.time()
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            today, monthly = spent(conn, time.strftime("%Y-%m-%d", time.gmtime(now)), time.strftime("%Y-%m", time.gmtime(now)))
            over = "" if settings.free else "daily" if today >= settings.daily_cap else ("monthly" if monthly >= settings.monthly_cap else "")
            row = _insert(conn, settings, specialist, model, 0.0 if over else reserve_usd, "capped" if over else "pending", now)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    if over:
        spent_usd, cap = (today, settings.daily_cap) if over == "daily" else (monthly, settings.monthly_cap)
        raise Capped("capped: %s LLM spend ~$%.4f has reached the cap $%.4f (KERNO_LLM_%s_CAP_USD); no request was sent." % (over, spent_usd, cap, over.upper()))
    return row


def _finish(row: int, status: str, usd: float, started: float, hit: int = 0, miss: int = 0, completion: int = 0) -> None:
    try:
        conn = db.connect()
        try:
            conn.execute("UPDATE llm_usage SET status=?, estimated_usd=?, duration_ms=?, prompt_cache_hit_tokens=?, prompt_cache_miss_tokens=?, completion_tokens=? WHERE id=?",
                         (status, usd, (time.perf_counter() - started) * 1000, hit, miss, completion, row))
        finally:
            conn.close()
    except sqlite3.Error:
        return                           # the reservation row stays: spend is then over-estimated, never lost


def _int(value) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


def _usage(data: dict):
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    prompt, completion = _int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens"))
    hit = _int(usage.get("prompt_cache_hit_tokens"))
    if not hit and isinstance(usage.get("prompt_tokens_details"), dict):
        hit = _int(usage["prompt_tokens_details"].get("cached_tokens"))
    miss = _int(usage.get("prompt_cache_miss_tokens")) or max(0, prompt - hit)
    return hit, miss, completion


def _without_leading_thinking(text: str) -> str:
    """Drop ``<think>...</think>`` blocks that come before the answer; a tag inside the JSON itself (quoted code) is left alone."""
    while True:
        start, brace = text.find("<think>"), text.find("{")
        end = text.find("</think>", start + 7) if start >= 0 else -1
        if start < 0 or end < 0 or (0 <= brace < start):
            return text
        text = text[:start] + text[end + 8:]


def _balanced_objects(text: str):
    """Yield each outermost ``{...}`` span, tracking strings and escapes; nothing nested inside a span is yielded again."""
    depth, start, quoted, escaped = 0, -1, False, False
    for index, ch in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quoted = False
        elif ch == '"' and depth:
            quoted = True
        elif ch == "{":
            if not depth:
                start = index
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if not depth:
                yield text[start:index + 1]


def parse_json_reply(text: str) -> dict:
    """The first outermost JSON object in ``text``: thinking blocks, code fences and surrounding prose are ignored, raw newlines inside strings are
    tolerated. Broken or truncated JSON is never repaired or guessed at."""
    why = "no complete {...} object in the reply"
    for candidate in _balanced_objects(_without_leading_thinking(text)):
        try:
            data = json.loads(candidate, strict=False)
        except ValueError as exc:
            why = str(exc)[:120]
            continue
        if isinstance(data, dict):
            return data
    raise LLMError("the model did not return a JSON object (%d characters of text; %s)" % (len(text), why))


def keep_bad_replies(specialist: str, entries) -> str:
    """Keep the latest unusable reply or replies (redacted) for diagnosis; ``entries`` are (reason, http status, finish_reason, raw text).
    Returns the note for the error line."""
    try:
        path = os.path.join(config.home_str(), "last_bad_reply.txt")
        parts = ["%s | attempt %d | HTTP %s | finish_reason=%s | %s\n%s" % (specialist, number, status, finish or "?", reason, raw[:20_000])
                 for number, (reason, status, finish, raw) in enumerate(entries, 1)]
        platform_io.atomic_write_text(path, redactor.redact("\n\n".join(parts)))
        return " Reply kept in " + path
    except OSError:
        return ""


def chat(specialist: str, system: str, context: str, task: str, *, images=(), thinking: bool = False, max_tokens: int = 4000,
         settings: Optional[Settings] = None) -> dict:
    """One request. ``system`` is the static prefix (cache friendly); ``context`` may be cut to fit; ``task`` comes last and is never cut.
    ``images`` are ``data:`` URLs. Returns {"json", "usd", "ms", "hit", "miss", "completion", "cache_pct", "model", "truncated", "raw", "finish",
    "http_status"}."""
    settings = (settings or Settings()).require()
    model = settings.vision_model if images else settings.model
    if images and not settings.capabilities["supports_vision"]:
        raise LLMError("provider %s does not accept images" % settings.provider)
    if not DRY_RUN:
        check_repository(settings, specialist, model)
    context, task = redactor.redact(context), redactor.redact(task)
    room = settings.max_input - len(system) - len(task)
    if room < 0:
        raise LLMError("the task text alone exceeds KERNO_LLM_MAX_INPUT_CHARS=%d" % settings.max_input)
    truncated = len(context) > room
    if truncated:
        context = context[:max(0, room - 40)] + "\n[... context cut to fit ...]\n"
    text = context + "\n\n" + task
    content = [{"type": "text", "text": text}] + [{"type": "image_url", "image_url": {"url": url}} for url in images] if images else text
    body = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}], "max_tokens": max_tokens, "stream": False}
    think = {"on": True, "off": False}.get(settings.thinking, thinking)
    if settings.capabilities["supports_thinking"]:        # never sent to a provider that does not define it
        body["thinking"] = {"type": "enabled" if think else "disabled"}
    if settings.capabilities["supports_json_mode"]:
        body["response_format"] = {"type": "json_object"}
    if DRY_RUN:
        low_tokens = (len(system) + len(text)) // 4 + 400 * len(images)
        high_tokens = (len(system) + len(text)) // 3 + 1500 * len(images)
        peak, off_peak = 1769997600, 1769860800          # a Monday 02:00 UTC and a Saturday: only the tariff matters
        from kerno.llm import policy
        raise DryRun({"policy": "LOCAL_MODEL" if settings.free else policy.label(), "specialist": specialist, "provider": settings.provider, "model": model, "bytes": len(json.dumps(body).encode("utf-8")),
                      "tokens_low": low_tokens, "tokens_high": high_tokens, "max_output": max_tokens, "truncated": truncated,
                      "usd_low": pricing.cost(settings.provider, model, low_tokens, 0, 200, off_peak),
                      "usd_high": pricing.cost(settings.provider, model, 0, high_tokens, max_tokens, peak)})
    reserve = pricing.cost(settings.provider, model, 0, (len(system) + len(text)) // 3 + 1500 * len(images), max_tokens)
    row = _reserve(settings, specialist, model, reserve)
    headers = {"Content-Type": "application/json", "User-Agent": "kerno"}
    if settings.key:
        headers["Authorization"] = "Bearer " + settings.key
    url = settings.endpoint
    started = time.perf_counter()
    try:
        request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        with _opener(url).open(request, timeout=TIMEOUT) as response:
            raw, status = response.read(MAX_REPLY_BYTES), response.status
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            raise ValueError("reply is not an object")
    except urllib.error.HTTPError as exc:
        detail = exc.read(2000).decode("utf-8", errors="replace")
        _finish(row, "http_%d" % exc.code, 0.0, started)
        raise LLMError("HTTP %d from %s: %s" % (exc.code, settings.provider, _clean_error(detail, settings))) from None
    except (OSError, ValueError) as exc:      # URLError and socket timeouts are OSError
        timed_out = "timed out" in str(exc).lower()
        _finish(row, "timeout" if timed_out else "error", reserve if timed_out else 0.0, started)       # a timed-out request may still be billed
        raise LLMError("request to %s failed: %s" % (settings.provider, "timed out after %d s" % TIMEOUT if timed_out else _clean_error(str(exc), settings))) from None
    hit, miss, completion = _usage(data)
    usd = pricing.cost(settings.provider, model, hit, miss, completion) if (hit or miss or completion) else reserve
    ms = (time.perf_counter() - started) * 1000
    reply, finish = "", ""
    try:
        choice = data["choices"][0]
        finish = str(choice.get("finish_reason") or "")[:20]
        reply = str(choice["message"]["content"] or "")
        parsed = parse_json_reply(reply)
    except (KeyError, IndexError, TypeError, AttributeError, LLMError) as exc:
        _finish(row, "bad_reply", usd, started, hit, miss, completion)
        reason = str(exc) if isinstance(exc, LLMError) else "the reply had no message content"
        kept = keep_bad_replies(specialist, [(reason, status, finish, reply)])
        raise BadReply("%s (finish_reason=%s).%s" % (reason, finish or "?", kept), reason=reason, raw=reply, finish=finish, status=status, usd=usd) from None
    _finish(row, "ok", usd, started, hit, miss, completion)
    total = hit + miss
    return {"json": parsed, "usd": usd, "ms": ms, "hit": hit, "miss": miss, "completion": completion,
            "cache_pct": round(100.0 * hit / total, 1) if total else 0.0, "model": model, "truncated": truncated,
            "raw": reply, "finish": finish, "http_status": status}


def budget_report(settings: Optional[Settings] = None) -> dict:
    """Numbers for ``kerno doctor``. No network."""
    settings = settings or Settings()
    conn = db.connect()
    try:
        today, monthly = spent(conn, time.strftime("%Y-%m-%d", time.gmtime()), time.strftime("%Y-%m", time.gmtime()))
        calls, capped, hit, miss = conn.execute(
            "SELECT COALESCE(SUM(status<>'capped'),0), COALESCE(SUM(status='capped'),0), COALESCE(SUM(prompt_cache_hit_tokens),0), "
            "COALESCE(SUM(prompt_cache_miss_tokens),0) FROM llm_usage").fetchone()
    finally:
        conn.close()
    return {"provider": settings.provider, "configured": settings.provider != "off" and (not settings.key_name or bool(settings.key)),
            "today_usd": round(today, 6), "daily_cap_usd": settings.daily_cap, "daily_left_usd": round(max(0.0, settings.daily_cap - today), 6),
            "month_usd": round(monthly, 6), "monthly_cap_usd": settings.monthly_cap, "monthly_left_usd": round(max(0.0, settings.monthly_cap - monthly), 6),
            "calls": int(calls), "capped": int(capped), "cache_hit_pct": round(100.0 * hit / (hit + miss), 1) if hit + miss else 0.0}


def say(text) -> str:
    """Model output is untrusted data: one line, no control characters, capped."""
    return "".join(ch for ch in " ".join(str(text).split()) if ch.isprintable())[:400]


def footer(result: dict) -> str:
    return "[%s | ~$%.5f | %d ms | cache hit %.1f%% | in %d, out %d tokens%s]" % (
        result["model"], result["usd"], result["ms"], result["cache_pct"], result["hit"] + result["miss"], result["completion"],
        " | input was cut" if result["truncated"] else "")
