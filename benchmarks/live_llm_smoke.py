"""Live smoke test for the optional specialists (D24 critique, D25 scout, D26 eye, D27 distill). Costs a fraction of a cent.

Needs a key the way Kerno normally finds it (process environment, KERNO_ENV_FILE or ~/.kerno/.env). Only synthetic content is sent: two throw-away
repositories, one generated PNG and, for D27, an isolated temporary database seeded with made-up evidence. The key is never printed. Run:  python benchmarks/live_llm_smoke.py [d24 d25 d26 d27 d28]
"""

import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from kerno import config  # noqa: E402
from kerno.llm import client  # noqa: E402

CLI = str(ROOT / "bin" / "kerno_cli.py")


def run(cwd, *args, env=None):
    done = subprocess.run([sys.executable, CLI, *args], cwd=cwd, capture_output=True, timeout=120, env=env)
    print("$ kerno %s  -> exit %d" % (" ".join(args[:2]), done.returncode))
    print((done.stdout + done.stderr).decode("utf-8", errors="replace").rstrip())
    return done.returncode


def repo(lab, name, files):
    root = lab / name
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body, encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid", *args], cwd=root, check=True, capture_output=True, timeout=60)
    env = {"env": None}
    subprocess.run([sys.executable, CLI, "llm", "allow", "--note", "synthetic smoke-test repository"], cwd=root, check=True, capture_output=True, timeout=60, **env)
    return root


def png(path):
    """A mock screen with planted defects: black box logo, two misaligned buttons, a bar running off the edge, a nearly invisible caption."""
    width, height = 480, 320
    boxes = ((16, 128, 16, 64, (0, 0, 0)), (16, 216, 96, 136, (37, 99, 235)), (240, 440, 108, 148, (37, 99, 235)),
             (300, 480, 200, 240, (220, 38, 38)), (16, 300, 270, 290, (236, 236, 236)))
    rows = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            row.extend(next((c for x0, x1, y0, y1, c in boxes if x0 <= x < x1 and y0 <= y < y1), (255, 255, 255)))
        rows.append(b"\x00" + bytes(row))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        client.Settings().require()
    except client.NotConfigured as exc:
        print("SKIP: %s" % exc)
        return 2
    wanted = {a.lower() for a in sys.argv[1:]} or {"d24", "d25", "d26", "d27", "d28"}
    lab = Path(tempfile.mkdtemp(prefix="kerno_live_"))
    codes = []
    try:
        if "d24" in wanted:
            critique(lab, codes)
        if "d25" in wanted:
            scout(lab, codes)
        if "d26" in wanted:
            eye(lab, codes)
        if "d27" in wanted:
            distill(lab, codes)
        if "d28" in wanted:
            prefix_cache(lab, codes)
    finally:
        shutil.rmtree(lab, ignore_errors=True)
    return 0 if not any(codes) else 1


def critique(lab, codes):
    print("=== D24 critique")
    d24 = repo(lab, "d24", {"app/money.py": "def split_bill(total_cents, people):\n    share = total_cents // people\n    return [share] * people\n"})
    run(d24, "spec", "save", "split", "--gear", "surgical", "--summary", "split_bill must never lose a cent and must reject people <= 0 with ValueError")
    (d24 / "app/money.py").write_text("def split_bill(total_cents, people):\n    if people < 0:\n        raise ValueError('people')\n"
                                      "    share = total_cents // people\n    return [share] * people\n", encoding="utf-8")
    codes.append(run(d24, "critique"))


def scout(lab, codes):
    print("\n=== D25 scout")
    files = {"shop/__init__.py": "", "shop/app.py": "from shop import auth, orders\n\n\ndef handle(request):\n    user = auth.current_user(request)\n    return orders.show(request['order_id'], user)\n",
             "shop/auth.py": "SESSIONS = {}\n\n\ndef current_user(request):\n    return SESSIONS.get(request.get('sid'))\n",
             "shop/orders.py": "ORDERS = {}\n\n\ndef show(order_id, user):\n    return ORDERS.get(order_id)\n"}
    files.update({"shop/%s.py" % t: "def %s_job(value):\n    return value + %d\n" % (t, i) for i, t in enumerate(("cart", "stock", "email", "report", "config", "search"))})
    codes.append(run(repo(lab, "d25", files), "scout", "customers can see other customers' orders, find where the ownership check is missing"))


def eye(lab, codes):
    print("\n=== D26 eye")
    png(lab / "shot.png")
    codes.append(run(lab, "eye", str(lab / "shot.png"), "--context", "mock screen: logo top left, two buttons that should align, a progress bar, a caption"))


SEEDS = (("`client fetch` needs --timeout here", "fail #1 exit=124 -> pass #2; first error: request hung until killed, passing --timeout 10 fixed it"),
         ("`report build` must use UTF-8 here", "fail #3 exit=1 -> pass #4; first error: UnicodeDecodeError cp1252 on Windows, opening with encoding utf-8 fixed it"),
         ("`export run` must close its files here", "fail #5 exit=1 -> pass #6; first error: PermissionError, an unclosed file handle kept the file locked"))


def distill(lab, codes):
    print("\n=== D27 distill (isolated database)")
    root = repo(lab, "d27", {"app.py": "VALUE = 1\n"})
    home = lab / "d27_home"
    key_file = os.environ.get("KERNO_ENV_FILE") or str(Path(config.home_str()) / ".env")     # the key is found where it already is; it is not copied
    env = dict(os.environ, KERNO_HOME=str(home), KERNO_ENV_FILE=key_file)
    seed = ("import sys; sys.path.insert(0, %r); from kerno import project; from kerno.instincts import engine; repo = project.resolve().repo_id; "
            "[engine.add(rule, why, repo, source='kerno_run', fail_run_id=n * 2 + 1, pass_run_id=n * 2 + 2) for n, (rule, why) in enumerate(%r)]") % (str(ROOT / "src"), SEEDS)
    subprocess.run([sys.executable, "-c", seed], cwd=root, env=env, check=True, timeout=60)
    secret = client.Settings().key
    code = run(root, "distill", "--apply-candidates", env=env)
    conn = sqlite3.connect(str(home / "kerno.sqlite"))
    try:
        statuses = [r[0] for r in conn.execute("SELECT status FROM instincts")]
        drafted = conn.execute("SELECT COUNT(*) FROM instinct_evidence WHERE source='import'").fetchone()[0]
        usage = conn.execute("SELECT specialist, status, estimated_usd, duration_ms FROM llm_usage").fetchall()
        dump = "\n".join(conn.iterdump())
    finally:
        conn.close()
    checks = {"exit 0": code == 0, "new candidate rules stored": drafted >= 1, "every rule is still a candidate": set(statuses) == {"candidate"},
              "one llm_usage row, status ok": [u[:2] for u in usage] == [("distill", "ok")], "the key is not in the database": bool(secret) and secret not in dump}
    for label, good in checks.items():
        print("  %s: %s" % ("PASS" if good else "FAIL", label))
    print("  instincts: %d (%d from distill); usage: %s" % (len(statuses), drafted, [(u[0], u[1], round(u[2], 5), round(u[3])) for u in usage]))
    codes.append(0 if all(checks.values()) else 1)


def prefix_cache(lab, codes):
    """Two small critiques with the same static system prompt in an isolated database: what does the provider report as cached the second time?"""
    print("\n=== D28 prefix cache (isolated database)")
    home = lab / "d28_home"
    key_file = os.environ.get("KERNO_ENV_FILE") or str(Path(config.home_str()) / ".env")
    env = dict(os.environ, KERNO_HOME=str(home), KERNO_ENV_FILE=key_file)
    root = lab / "d28"
    root.mkdir()
    (root / "money.py").write_text("def split(total, people):\n    return [total // people] * people\n", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid", *args], cwd=root, check=True, capture_output=True, timeout=60)
    subprocess.run([sys.executable, CLI, "llm", "allow", "--note", "synthetic"], cwd=root, env=env, check=True, capture_output=True, timeout=60)
    for number, body in enumerate(("[total // people for _ in range(people)]", "[total // max(people, 1)] * people"), 1):
        (root / "money.py").write_text("def split(total, people):\n    return %s\n" % body, encoding="utf-8")
        done = subprocess.run([sys.executable, CLI, "critique"], cwd=root, env=env, capture_output=True, timeout=180)
        print("call %d: exit %d | %s" % (number, done.returncode, done.stdout.decode("utf-8", errors="replace").strip().splitlines()[-1] if done.stdout else done.stderr.decode()[:200]))
    conn = sqlite3.connect(str(home / "kerno.sqlite"))
    try:
        rows = conn.execute("SELECT status, prompt_cache_hit_tokens, prompt_cache_miss_tokens, completion_tokens, estimated_usd, duration_ms FROM llm_usage ORDER BY id").fetchall()
    finally:
        conn.close()
    for number, r in enumerate(rows, 1):
        print("  llm_usage %d: status=%s cache_hit=%d cache_miss=%d out=%d usd=%.5f ms=%d" % (number, r[0], r[1], r[2], r[3], r[4], r[5]))
    spent = sum(r[4] for r in rows)
    print("  total estimated USD %.5f (limit 0.004); second call cache_hit_tokens=%s" % (spent, rows[1][1] if len(rows) > 1 else "n/a"))
    codes.append(0 if len(rows) == 2 and all(r[0] == "ok" for r in rows) and spent < 0.004 else 1)


if __name__ == "__main__":
    sys.exit(main())
