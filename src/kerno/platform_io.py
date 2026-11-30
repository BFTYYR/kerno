"""Cross-platform I/O primitives. Windows is the hard case, so it is the design target.

* ``setup_utf8``: hooks talk JSON over stdin/stdout; a legacy console code page (cp1254, cp1252) must never raise.
* ``atomic_write_bytes``: temp file in the same directory + fsync + ``os.replace`` with bounded exponential backoff, because on Windows an open
  or AV-scanned destination makes ``os.replace`` raise ``PermissionError`` (WinError 5/32/33) under parallel hooks.
  Bytes in, bytes out: no newline translation (CRLF files stay CRLF).
"""

from __future__ import annotations

import errno
import os
import sys
import time

_RETRYABLE_WINERROR = (5, 32, 33)      # access denied, sharing violation, lock violation


def setup_utf8() -> list:
    """Reconfigure stdin/stdout/stderr to UTF-8 (never raises). Returns the names of streams that could not be reconfigured (redirected or closed)."""
    failed = []
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        try:
            if name == "stdin":
                stream.reconfigure(encoding="utf-8", errors="replace")
            else:
                stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")   # Windows would add a byte per line
        except (AttributeError, ValueError, OSError):
            failed.append(name)
    return failed


def _retryable(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    return getattr(exc, "winerror", None) in _RETRYABLE_WINERROR or exc.errno in (errno.EACCES, errno.EBUSY)


def atomic_write_bytes(path, data: bytes, retries: int = 8, base_delay: float = 0.01) -> None:
    """Write ``data`` to ``path`` atomically. Raises the last OSError only if every retry fails (about 2.5 s of waiting)."""
    import random
    import uuid
    path = os.fspath(path)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = os.path.join(directory, ".%s.%d.%s.tmp" % (os.path.basename(path), os.getpid(), uuid.uuid4().hex[:8]))
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(retries):
            try:
                os.replace(tmp, path)
                return
            except OSError as exc:
                if not _retryable(exc) or attempt == retries - 1:
                    raise
                time.sleep(base_delay * (2 ** attempt) * (0.5 + random.random()))
    finally:
        _remove_if_present(tmp)


def atomic_write_text(path, text: str) -> None:
    """UTF-8 text without newline translation."""
    atomic_write_bytes(path, text.encode("utf-8"))


def _remove_if_present(path) -> bool:
    """Temp-file cleanup. After a successful ``os.replace`` the temp name is gone, so a missing file is the normal case."""
    try:
        os.unlink(path)
        return True
    except OSError:
        return False
