# Security: assume hostile input
- Secrets never enter code, logs, chat or git; name the key, not the value.
- Check ownership on every id taken from a URL or form (IDOR).
- Escape on output; parametrize SQL; no `shell=True`, `eval`, `pickle` on input.
- Every network and subprocess call has a timeout.
- Gate: `kerno audit` and `kerno verify --changed`.
