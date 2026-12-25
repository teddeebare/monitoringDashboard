# Working on this fork

A homelab monitoring dashboard: FastAPI and SQLite in `backend/`, plain ES modules with no build step in
`frontend/`, a push agent in `agent/`. It is a fork of `mhaziq007/monitoringDashboard`. `ROADMAP.md` lists
what this fork is for and what comes next. The new Rust agent and SNMP poller are two sibling repositories,
`wyrmwatch-agent` and `wyrmwatch-snmpagent`; `docs/AGENT_PLAN.md` is the plan. A new machine is set up from
`docs/DEV_SETUP.md`. The details that cannot be public (server names and addresses, where keys live) are in the
maintainer's own private repository, cloned beside this one as `homelab`: read its `CLAUDE.md` and
`PRIVATE-INFO.md` before any task that touches a server, and never copy from it into this repository. Its
`wyrmwatch/scan-public.sh` checks the public repositories for anything private; run it before a push.

## This repository is public

- Commits are authored as `teddeebare` with the account's GitHub no-reply address. In a fresh clone set both
  before the first commit: `git config user.name teddeebare` and
  `git config user.email 101164325+teddeebare@users.noreply.github.com`.
- No real names, email addresses, domains, server names or addresses of anyone's own network in code, tests,
  documentation or commit messages. Use examples such as `192.168.1.10` and `example.com`.
- No tokens or keys, and none of the git-ignored `*.local.json` files.

## Branches

- `main` follows Muhammad's (`upstream`); do not commit to it.
- `dev` is this fork's work. Do larger features on a branch off `dev` and merge back.
- Bring in his changes with `git fetch upstream && git merge upstream/main` on `dev`.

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
