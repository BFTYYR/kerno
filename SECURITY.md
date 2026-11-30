# Security policy

## Model

Kerno is local first. The core (shield, output folding, memory, instincts, symbols, verify, audit, budget, doctor) makes **no network request** and has no runtime
dependency. Its data stays in `~/.kerno` (SQLite and small JSON files). The only network code is `src/kerno/llm/`, which is off unless you configure a provider.

## Secret redaction, and its limits

Text that Kerno stores, shows after folding, or sends to a provider passes a redactor first. The redactor is **pattern based** (common token shapes, private key
headers, `password=`-style assignments, credentials in URLs). It can miss a secret that has no recognisable shape. Do not treat it as a guarantee.

The shield refuses reads of obvious secret files and asks before some destructive commands. It is a safety net against accidents, not a sandbox: a determined or
indirect command can get around it.

## What the optional specialists send

- `scout`, `critique`, `distill`: redacted text to the provider you configured. Never read: `.env*`, `*.pem`, `*.key`, `id_rsa*`, `settings.json`, MCP config,
  bootstrap password files. Git-ignored files are not collected.
- `eye`: **screenshots cannot be redacted.** Whatever is visible is sent. Do not send screens that show secrets or other people's personal data.
- Do not enable any of them for code or screens that must not leave your machine.

Keys are read from the process environment, `KERNO_ENV_FILE` or `~/.kerno/.env`. A project's own `.env` is not read unless you point `KERNO_ENV_FILE` at it.
Keys are never printed, logged or stored by Kerno. `.env.example` contains no secrets.

An unusable model reply is kept, redacted, in `~/.kerno/last_bad_reply.txt` (latest one or two only). Delete it whenever you like.

## Prompt injection

Repository content, images and model replies are untrusted data. Specialist output is printed as text, capped, and never executed; rules drafted by `distill`
stay candidates until a person approves them. Read the output critically.

## Supported versions

The latest release.

## Reporting a vulnerability

Please do **not** open a public issue for a vulnerability. Use the repository's private vulnerability reporting ("Security" tab, "Report a vulnerability").
Include the version, operating system, steps to reproduce and the impact, with any secrets removed. This is a volunteer project: there is no bounty and no
guaranteed response time.
