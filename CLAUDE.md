# Working on Wyrmwatch

A homelab monitoring dashboard: FastAPI and SQLite in `backend/`, plain ES modules with no build step in
`frontend/`, a push agent in `agent/`. `ROADMAP.md` lists what comes next. A new agent in Rust and an SNMP poller
are separate repositories, [wyrmwatch-agent](https://github.com/teddeebare/wyrmwatch-agent) and
[wyrmwatch-snmpagent](https://github.com/teddeebare/wyrmwatch-snmpagent); `docs/AGENT_PLAN.md` is the plan. A new
machine is set up from `docs/DEV_SETUP.md`. Instructions that belong to one person or one network go in
`CLAUDE.local.md`, which is git-ignored.

## This repository is public

- No real names, email addresses, domains, server names or addresses of anyone's own network in code, tests,
  documentation or commit messages. Use examples such as `192.168.1.10` and `example.com`.
- No tokens or keys, and none of the git-ignored `*.local.json` files.
- The name and address on a commit are published. Check `git config user.name` and `user.email` in a fresh clone.
- Do larger features on a branch and merge back.

## Checking a change

```
python -m venv .venv
.venv/bin/pip install -r backend/requirements.txt -r agent/requirements.txt -r requirements-dev.txt
.venv/bin/pytest
for f in frontend/js/*.js; do node --input-type=module --check < "$f"; done
```

On Windows use `.venv\Scripts\`, set `PYTHONUTF8=1`, add `--ignore=tests/test_restore.py`, and expect two failures
that the original code also has there.

Before starting the app on a developer machine, write a `backend/services.local.json` of your own: the shipped
`services.json` points at private network addresses and the app probes whatever is listed.

## Conventions

- Anything a user might want to change belongs in Settings, not in a file or a constant.
- Pages have no inline scripts or `on...=` attributes (a test checks).
- A settings change is audited: add the `..._changed` event to `backend/audit.py`.
- The dashboard does not run as root. Keep it that way; only the agent does.
