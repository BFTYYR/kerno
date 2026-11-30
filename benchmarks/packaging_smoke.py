"""Install Kerno into a throw-away venv and exercise it from OUTSIDE the source tree. Used by CI on three operating systems; runs offline.

Needs ``setuptools`` visible to the venv (``--system-site-packages`` is used so a machine that can build Kerno needs no download).
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(command, cwd, env, expect=0, stdin=None):
    done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, timeout=600, input=stdin)
    text = (done.stdout + done.stderr).decode("utf-8", errors="replace")
    if done.returncode != expect:
        raise SystemExit("FAILED (exit %d, expected %d): %s\n%s" % (done.returncode, expect, " ".join(map(str, command)), text[-3000:]))
    return text


def main() -> int:
    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="kerno_pkg_")))      # long form, not RUNNER~1
    try:
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "KERNO_HOME")}
        env.update(KERNO_HOME=str(work / "khome"), HOME=str(work / "user"), USERPROFILE=str(work / "user"), PIP_DISABLE_PIP_VERSION_CHECK="1")
        (work / "user").mkdir()
        (work / "elsewhere").mkdir()
        venv.EnvBuilder(with_pip=True, system_site_packages=True).create(work / "venv")
        python = work / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        run([python, "-m", "pip", "install", "-q", "--no-build-isolation", "--no-deps", "--ignore-installed", str(ROOT)], work / "elsewhere", env)
        away = work / "elsewhere"
        where = run([python, "-c", "import kerno,sys;sys.stdout.write(kerno.__file__)"], away, env).strip()
        if str(ROOT) in where and "venv" not in where:
            raise SystemExit("FAILED: the venv imported the source tree: " + where)
        package = Path(where).parent
        commands = sorted(p.name for p in (package / "commands").glob("*.md"))
        rules = sorted(p.name for p in (package / "rules").glob("*.md"))
        if commands != sorted(p.name for p in (ROOT / "src" / "kerno" / "commands").glob("*.md")) or len(rules) != 4:
            raise SystemExit("FAILED: packaged assets differ: %d commands, %d rules" % (len(commands), len(rules)))
        run([python, "-m", "kerno", "--help"], away, env)
        plan = run([python, "-m", "kerno", "install", "--scope", "user", "--dry-run"], away, env)
        if "nothing written" not in plan or (work / "user" / ".claude").exists():
            raise SystemExit("FAILED: dry run wrote something")
        run([python, "-m", "kerno", "install", "--scope", "user"], away, env)
        settings = json.loads((work / "user" / ".claude" / "settings.json").read_text(encoding="utf-8"))
        command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        entry = (package / "hooks" / "entry.py").as_posix()
        # Windows paths are case-insensitive: Python 3.10 reports "lib\\site-packages" where the hook command says "Lib"
        if os.path.normcase(entry) not in os.path.normcase(command):
            raise SystemExit("FAILED: hook command does not use the installed entry.py: " + command)
        blocked = run([python, "-I", "-S", entry, "pre-tool"], away, env, expect=2, stdin=b'{"tool_name":"Bash","tool_input":{"command":"rm -rf /"}}')
        if "Kerno" not in blocked:
            raise SystemExit("FAILED: the installed hook did not answer: " + blocked)
        run([python, "-m", "kerno", "demo"], away, env)
        run([python, "-m", "kerno", "uninstall", "--clean", "--scope", "user"], away, env)
        left = [p for p in (work / "user" / ".claude").rglob("*") if p.is_file() and ".kerno-backup-" not in p.name]
        if left:
            raise SystemExit("FAILED: uninstall --clean left %s" % left)
        print("packaging smoke: OK (%d commands, %d rules, installed entry.py hook, demo, clean uninstall)" % (len(commands), len(rules)))
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
