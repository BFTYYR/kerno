"""``kerno eye <png|jpg|folder> [--context "<note>"]``: a vision model looks for layout defects in up to 4 screenshots.

The model is never asked for pixel coordinates: it names a region and optionally a box in percent. Both are validated here, and pixel positions it
writes into free text anyway are removed. A vision model does not MEASURE contrast: exact WCAG ratios come from DOM tools.

Images cannot be redacted: whatever is visible on the screenshot is sent. Do not point this at screens that show secrets or personal data.
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import struct

from kerno import project
from kerno.llm import client, context, prompts

MAX_IMAGES = 4
MAX_BYTES = 4 * 1024 * 1024
_MAGIC = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg"}


WCAG_NOTE = "A vision model does not measure contrast; use a deterministic DOM tool for exact WCAG ratios."
_JPEG_SOF = (0xC0, 0xC1, 0xC2, 0xC3)
_XY = re.compile(r"\(?\s*\b[xy](?:\s*(?:[=:≈~]|about|at|from|of)\s*|\s+)\d{1,5}(?:\.\d+)?(?:\s*(?:px)?\s*(?:[-–—]|to)\s*\d+(?:\.\d+)?)?(?:\s*px)?", re.IGNORECASE)
_PAIR = re.compile(r"[\(\[]\s*\d{1,5}\s*,\s*\d{1,5}(?:\s*,\s*\d{1,5}\s*,\s*\d{1,5})?\s*[\)\]]")
_PX = re.compile(r"(\d+(?:\.\d+)?)\s*(?:px\b|pixels?\b)", re.IGNORECASE)


def read_image_dimensions(path: str):
    """(width, height) from the PNG IHDR or a JPEG SOF0..SOF3 header, or None for anything else (including truncated files). Never raises."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(24)
            if head.startswith(b"\x89PNG\r\n\x1a\n") and head[12:16] == b"IHDR":
                width, height = struct.unpack(">II", head[16:24])
                return (width, height) if width and height else None
            if not head.startswith(b"\xff\xd8"):
                return None
            fh.seek(2)
            for _ in range(1000):                      # bounded: a hostile file must not keep us walking
                byte = fh.read(1)
                while byte and byte != b"\xff":
                    byte = fh.read(1)
                while byte == b"\xff":
                    byte = fh.read(1)
                if not byte:
                    return None
                marker = byte[0]
                if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                    continue                           # markers without a length
                size = struct.unpack(">H", fh.read(2))[0]
                if marker in _JPEG_SOF:
                    height, width = struct.unpack(">HH", fh.read(5)[1:5])
                    return (width, height) if width and height else None
                if marker in (0xD9, 0xDA) or size < 2:
                    return None
                fh.seek(size - 2, os.SEEK_CUR)
    except (OSError, struct.error):
        return None
    return None


def clean_bbox(box):
    """[x1, y1, x2, y2] in percent, clipped to 0..100; None when it is not four finite numbers describing a real area."""
    if not isinstance(box, list) or len(box) != 4:
        return None
    values = []
    for item in box:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            return None
        values.append(round(min(100.0, max(0.0, float(item))), 1))
    x1, y1, x2, y2 = values
    return values if x1 < x2 and y1 < y2 else None


def scrub_pixels(text: str, size) -> str:
    """Remove pixel positions from free text; ``NNpx`` stays only when it could fit inside the image (a spacing suggestion, not an impossible place)."""
    text = _PAIR.sub("", _XY.sub("", text))
    limit = max(size) if size else 0
    text = _PX.sub(lambda m: m.group(0) if limit and float(m.group(1)) <= limit else "?px", text)
    text = re.sub(r"\(\s*[,;]*\s*\)|\s+(?=[,;)])|(?<=[,;])\s*[,;)]+", "", text)           # punctuation left behind by the removals
    return " ".join(text.split()).rstrip(" ,;(")


def clean_findings(raw: list, sizes: list) -> list:
    """The model's findings forced into the contract. ``sizes[i]`` belongs to image i+1."""
    out = []
    for item in raw[:12]:
        if not isinstance(item, dict):
            continue
        number = item.get("image")
        number = number if isinstance(number, int) and not isinstance(number, bool) and 1 <= number <= len(sizes) else 1
        size = sizes[number - 1] if sizes else None
        region = str(item.get("region", "")).strip().lower()
        category = str(item.get("category", "")).strip().lower()
        finding = {"image": number, "severity": str(item.get("severity", "")).lower() if str(item.get("severity", "")).lower() in ("high", "medium", "low") else "medium",
                   "category": category if category in prompts.CATEGORIES else "other",
                   "region": region if region in prompts.REGIONS else "full-page", "bbox_pct": clean_bbox(item.get("bbox_pct"))}
        for key in ("element", "problem", "fix"):
            finding[key] = scrub_pixels(client.say(item.get(key, "")), size)
        out.append(finding)
    return out


def load(target: str):
    """(names, data URLs, sizes, notes). Only real PNG/JPEG content is accepted, whatever the file is called."""
    if os.path.isdir(target):
        paths = [os.path.join(target, n) for n in sorted(os.listdir(target)) if n.lower().endswith((".png", ".jpg", ".jpeg"))]
    elif os.path.isfile(target):
        paths = [target]
    else:
        raise client.LLMError("%s: no such file or folder" % target)
    names, urls, sizes, notes = [], [], [], []
    for path in paths:
        base = os.path.basename(path)
        if len(urls) >= MAX_IMAGES:
            notes.append("only the first %d images were sent" % MAX_IMAGES)
            break
        if context.blocked(base) or context.blocked(os.path.realpath(path)):
            notes.append("%s skipped (blacklisted name)" % base)
            continue
        with open(path, "rb") as fh:
            data = fh.read(MAX_BYTES + 1)
        mime = next((m for magic, m in _MAGIC.items() if data.startswith(magic)), None)
        if mime is None or len(data) > MAX_BYTES:
            notes.append("%s skipped (%s)" % (base, "not a PNG or JPEG" if mime is None else "larger than 4 MB"))
            continue
        names.append(base)
        urls.append("data:%s;base64,%s" % (mime, base64.b64encode(data).decode("ascii")))
        sizes.append(read_image_dimensions(path))
    if not urls:
        raise client.LLMError("no usable PNG/JPEG image: " + ("; ".join(notes) or "the folder has none"))
    return names, urls, sizes, notes


def run(target: str, note: str = "") -> dict:
    settings = client.Settings().require()
    names, urls, sizes, notes = load(target)
    if not client.DRY_RUN:                      # the screenshot may come from another repository than the current one
        folder = target if os.path.isdir(target) else os.path.dirname(os.path.abspath(target))
        places = [None] + ([folder] if project.resolve(folder).in_git else [])
        client.check_repository(settings, "eye", settings.vision_model, places)
    listing = "\n".join("image %d: %s (%s)" % (i, n, "%d x %d pixels (width x height)" % size if size else "size unknown")
                        for i, (n, size) in enumerate(zip(names, sizes), 1))
    try:
        result = client.chat("eye", prompts.EYE, listing, "Note from the developer: " + (note or "-"), images=urls, max_tokens=3000, settings=settings)
    except client.BadReply:
        raise
    except client.LLMError as exc:
        if str(exc).startswith(("HTTP 400", "HTTP 404", "HTTP 415", "HTTP 422")):
            raise client.LLMError("this endpoint or model did not accept images (KERNO_LLM_VISION_MODEL=%s). %s" % (settings.vision_model, exc)) from None
        raise
    raw = result["json"].get("findings")
    if not isinstance(raw, list):
        raise client.LLMError("the reply has no findings list; treat the screens as NOT inspected")
    contrast = result["json"].get("low_contrast_text")
    largest = max((s for s in sizes if s), default=None, key=lambda s: max(s))
    result.update(names=names, notes=notes, sizes=sizes, report={
        "verdict": client.say(result["json"].get("verdict", "?"))[:20], "findings": clean_findings(raw, sizes),
        "low_contrast_text": scrub_pixels(client.say(contrast), largest) if isinstance(contrast, str) and contrast.strip() else "NOT reported by the model: check it yourself",
        "note": WCAG_NOTE})
    return result


def render(result: dict) -> str:
    report = result["report"]
    shown = ", ".join("%s%s" % (n, " (%dx%d)" % s if s else "") for n, s in zip(result["names"], result["sizes"]))
    lines = ["kerno eye | %s | verdict: %s" % (shown, report["verdict"])]
    for f in report["findings"]:
        where = f["region"] + (" [%g,%g-%g,%g%%]" % tuple(f["bbox_pct"]) if f["bbox_pct"] else "")
        lines.append("  %-6s image %d %-17s %s, %s: %s  -> %s" % (f["severity"], f["image"], f["category"], where, f["element"], f["problem"], f["fix"]))
    if not report["findings"]:
        lines.append("  no findings")
    lines.append("low_contrast_text check: " + report["low_contrast_text"])
    lines.append("note: " + report["note"])
    lines += ["note: " + n for n in result["notes"]]
    return "\n".join(lines)


def main(argv) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="kerno eye")
    parser.add_argument("target")
    parser.add_argument("--context", default="")
    parser.add_argument("--json", action="store_true")
    ns = parser.parse_args(argv)
    result = run(ns.target, ns.context)
    if ns.json:
        print(json.dumps({**result["report"], "usage": {k: result[k] for k in ("usd", "ms", "cache_pct", "model")}}, indent=2, ensure_ascii=False))
    else:
        print(render(result))
        print(client.footer(result))
    return 0
