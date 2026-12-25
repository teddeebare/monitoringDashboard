# Setting up a development machine

Everything needed to work on the dashboard, the agent and the poller from any machine, so that each one you use
ends up the same. The steps are written for Windows. Linux and macOS need the same tools from their own package
managers, and Rust needs no special linker setup there (a normal C compiler such as `gcc` or Xcode's is enough).

The three repositories sit side by side in one folder:

| Repository | What it is |
|---|---|
| `monitoringDashboard` | The dashboard: FastAPI and SQLite in `backend/`, plain JavaScript in `frontend/`, the Python agent in `agent/`. Work is on `dev` |
| `wyrmwatch-agent` | The new Rust agent and its shared `wyrmwatch-core` crate. Work is on `main` |
| `wyrmwatch-snmpagent` | The Rust SNMP poller. Work is on `main` |
| `homelab` | The maintainer's private notes on their own git server: server names and addresses, where keys live. Not public and not needed by a contributor |

## 1. Tools

Open PowerShell and install with winget. Add `--source winget` if a certificate error appears.

```powershell
winget install --id Git.Git -e --source winget
winget install --id GitHub.cli -e --source winget
winget install --id Python.Python.3.12 -e --source winget
winget install --id OpenJS.NodeJS.LTS -e --source winget
winget install --id Rustlang.Rustup -e --source winget
```

Versions in use when this was written: Python 3.12, Node 26 (LTS), Git 2.56, GitHub CLI 2.108, Rust 1.100.
Newer is fine. Python 3.12 is the one the dashboard is tested on.

A shell that was open during an install does not see the new tools. Open a new one, or refresh the path:

```powershell
$env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')
```

### Rust needs a linker

Rust on Windows links with one of two toolchains. Use whichever is already there. Both also bring the C compiler
that the agent's TLS library needs.

- **Visual Studio Build Tools** (the "Desktop development with C++" workload, several gigabytes). If it is
  installed, the default `msvc` toolchain works and nothing else is needed.
- **MinGW and the GNU toolchain** (a few hundred megabytes), used on the laptop, which has no Visual Studio:

```powershell
winget install --id BrechtSanders.WinLibs.POSIX.UCRT -e --source winget
rustup toolchain install stable-x86_64-pc-windows-gnu
```

Then add `+stable-x86_64-pc-windows-gnu` to cargo commands:

```powershell
cargo +stable-x86_64-pc-windows-gnu test --all
```

Without a linker, `cargo` fails with `link.exe not found`. CI (GitHub Actions) builds and tests on Linux and on
Windows.

### A Linux binary from Windows

Unpack [Zig](https://ziglang.org/download/) (0.17.1 is in use), which compiles the C parts for Linux, and run in
Git Bash, from `wyrmwatch-agent`:

```bash
export RUSTUP_TOOLCHAIN=stable-x86_64-pc-windows-gnu      # only with the GNU toolchain
rustup target add x86_64-unknown-linux-musl
ZIG=C:/path/to/zig.exe sh tools/build-linux.sh
```

The result is `target/x86_64-unknown-linux-musl/release/wyrmwatch-agent`, one file that needs no libraries.

## 2. Git and GitHub

The repositories are public, and commits are authored as the fork's GitHub account with its no-reply address.
In every fresh clone, set both before the first commit:

```powershell
git config user.name teddeebare
git config user.email 101164325+teddeebare@users.noreply.github.com
```

Sign in to GitHub once per machine. It opens a browser to approve:

```powershell
gh auth login
```

Clone all three into one folder:

```powershell
mkdir ClaudeWorkspace; cd ClaudeWorkspace
git clone https://github.com/teddeebare/monitoringDashboard
git clone https://github.com/teddeebare/wyrmwatch-agent
git clone https://github.com/teddeebare/wyrmwatch-snmpagent
# maintainer only: the private notes repo `homelab` comes from the maintainer's own git server, not GitHub
cd monitoringDashboard
git checkout dev
git remote add upstream https://github.com/mhaziq007/monitoringDashboard
```

## 3. The dashboard

```powershell
python -m venv .venv
.venv\Scripts\pip install -r backend/requirements.txt -r agent/requirements.txt -r requirements-dev.txt
$env:PYTHONUTF8 = 1
.venv\Scripts\pytest --ignore=tests/test_restore.py
```

Expect two failures on Windows, which the original code also has there:
`test_geo.py::test_a_replaced_file_is_picked_up_without_a_restart` and
`test_remote_updates.py::test_transient_passes_signers_set_under_the_old_name`. `PYTHONUTF8` is needed for the
audit test.

Check the JavaScript:

```powershell
Get-ChildItem frontend/js/*.js | ForEach-Object { Get-Content $_ -Raw | node --input-type=module --check }
```

Before starting the app on a developer machine, write your own `backend/services.local.json` containing `[]`.
The shipped `services.json` points at private addresses, and the app probes whatever is listed. The file is
git-ignored.

## 4. The agent and the poller

```powershell
cd ..\wyrmwatch-agent
cargo test --all           # add +stable-x86_64-pc-windows-gnu if you use the GNU toolchain
cargo fmt --all -- --check
cargo clippy --all-targets -- -D warnings

cd ..\wyrmwatch-snmpagent
python -m venv .venv
.venv\Scripts\pip install -r tools/requirements.txt
.venv\Scripts\python tools\snmp-capture.py --selftest
```

The poller's Python environment is only for `tools/snmp-capture.py`, which records an SNMP device as a test
fixture. The fixtures themselves are in each repository and need no device.

## 5. Things that are not in the repositories

These stay out on purpose. Copy them between machines yourself, safely, and never commit them.

- **SSH access to your servers.** Create a key per machine with `ssh-keygen` and add its public half to each
  server's `authorized_keys`. Windows includes the OpenSSH client.
- **The release signing key**, the private key that signs release tags for the dashboard's updater. Only a
  machine that cuts releases needs it. Copy it with its permissions intact and give it a passphrase. The updater
  checks tags against the public half listed in `scripts/release_signers`.
- **`*.local.json` files**, such as `backend/services.local.json`. Each machine writes its own.
- **SNMP and iLO credentials.** The capture scripts ask for them when they run and never store them.

## 6. Recording a test machine

The capture tools run on the machine being recorded, not on the development machine.

- A Linux machine: `tools/capture-fixture.sh` in `wyrmwatch-agent`, then `tools/split-capture.py`. Run it once as
  a normal user and once with `sudo` to include what only root can read. See `fixtures/README.md` there.
- An SNMP device: `tools/snmp-capture.py` in `wyrmwatch-snmpagent`.

Both leave out serial numbers, MAC and IP addresses, names and time zones, and the output should still be read
through before a commit. These repositories are public.
