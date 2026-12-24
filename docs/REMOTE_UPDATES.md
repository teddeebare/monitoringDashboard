# Updating from the dashboard

Open **Settings → Software updates** as an administrator. The dashboard checks itself and eligible online agents every 45 minutes, even when the page is closed. New agents are picked up on the next minute scan. Failed checks retry after 15 minutes. **Check all** refreshes results on demand. Background checks never authorize an installation.

Choose **Update all agents** and confirm once. The queue uses the exact versions shown in the confirmation, reuses checks in progress and checks the remaining eligible agents for their latest signed release. Current agents are skipped. The queue continues if you close the page. An installation failure stops further installs. Use **Update selected** to limit the rollout. The dashboard requires separate approval because its restart briefly disconnects the browser.

## One-time setup

1. Upgrade the dashboard first. Then manually upgrade older agents once and restart them. Keep the existing agent key. Use the dashboard's HTTPS address or a private HTTP address such as `http://192.168.0.107:8000/api/report` or `http://100.74.164.111:8000/api/report`. No domain or certificate is needed on a private network.
2. Ensure the agent can read its Git origin without prompts, update a clean checkout (of a branch, not a detached commit) and restart its service. Use Python 3.10+ and Git with SSH signature verification support. HTTPS Git origins work without an SSH login to the dashboard.
3. Select **Check** for the device. The next report carries the request back to the agent. Allow both `POST /api/report` and `POST /api/updater/progress` through the reverse proxy. After reviewing the release, select **Update**.

The installed copy of `scripts/release_signers` contains the public key for this project's signed releases. An existing `WYRMWATCH_UPDATE_SIGNERS` override, service account's `~/.config/wyrmwatch/allowed_signers`, or system signer file takes precedence in that order. The system path is `/etc/wyrmwatch/allowed_signers` on Linux or `%ProgramData%/Wyrmwatch/allowed_signers` on Windows. Forks publishing their own releases should supply their own public key before enabling updates. Keep private signing keys off deployment hosts.

No worker registration, persistent update service or additional long-lived token is required. If you used the previous pilot, stop and disable its standalone updater service or task when transitioning. Keep the monitoring agent and dashboard running.

## Optional private HTTP for installations without HTTPS

No domain is required. Use a literal RFC 1918 address, Tailscale IPv4 address (100.64.0.0/10) or IPv6 unique local address (including Tailscale IPv6). Public IPs, ordinary DNS names, MagicDNS names, redirects and proxies are not accepted for signed HTTP. HTTPS still supports hostnames. Use HTTPS or a trusted local connection for browser administration. Signed messages authenticate the agent and dashboard but do not encrypt plain HTTP traffic.

Agents automatically sign private HTTP reports using the existing agent key. No additional setup is needed. If HTTPS ends at a reverse proxy and the dashboard sees a private HTTP connection, the dashboard requests a signed report on the next interval. Look for **Signed requests** under Software updates. Keep device clocks within 90 seconds of the dashboard.

All devices holding the shared key can authenticate messages for one another. Only share it among mutually trusted machines. Older HTTP agents transmit that key in clear text. Rotate it after upgrading if it may have been exposed. Existing per-device keys still take precedence for their hostnames.

Each signed request binds its endpoint, body, timestamp and random nonce with HMAC-SHA256. SQLite records accepted proofs through their expiry, including across server restarts. Replies are bound to the exact request. A job-specific credential is derived independently at both ends and never sent over HTTP. The helper also verifies the Git release signature and pinned commit before any installation. Older agents sending unsigned reports on remote HTTP can continue monitoring but cannot receive update jobs.

## Service permissions

Linux installs use a transient systemd service to survive the restart. Non-root installations require a running systemd user manager and noninteractive permission to restart the relevant units. Restrict that permission to the required commands, for example `/usr/bin/systemctl restart wyrmwatch-agent.service`. On a shared host the dashboard account needs permission to restart both the dashboard and the agent. Protect service files and the checkout against untrusted writers.

The dashboard expects its own agent to share its checkout and hostname. It contacts its own HTTP listener on port 8000 by default. For an existing installation with another port, set `WYRMWATCH_UPDATE_PORT` on the dashboard service. The Linux server installer sets this from its port option.

Windows agents use the existing **Wyrmwatch Agent** scheduled task. Check its account in elevated PowerShell with `(Get-ScheduledTask -TaskName 'Wyrmwatch Agent').Principal.UserId`. The task needs a checkout owned by its account, Git on its PATH and noninteractive access to the origin. A startup task running as SYSTEM uses different credentials from your desktop session. For a public repository, use an HTTPS origin with a dedicated SYSTEM-owned checkout. For a user-owned checkout, the installer's `-AtLogon` option runs under that user after sign-in. Avoid granting blanket Git trust to other users' checkouts. The dashboard server uses Linux systemd.

When an agent reports a changed revision, the dashboard cancels checks for its previous revision and any installations still waiting for those checks. An installation already restarting continues its normal health check. A manual upgrade does not authorize a new installation.

## Publishing and recovery

Publish an annotated SSH-signed release tag on an approved commit of the branch it is for. For example, on the publishing machine with the correct key and reviewed checkout

```sh
git -c gpg.format=ssh -c user.signingkey="$HOME/.ssh/release" tag -s v1.0.0 -m "Dashboard release 1.0.0" HEAD
git push origin refs/tags/v1.0.0
```

The helper checks the highest numeric vMAJOR.MINOR.PATCH tag that is in the chosen branch's history, verifies its SSH signature, and requires a fast-forward. A branch push alone does not publish a release. Each installation rechecks the exact approved revision. A changed dependency list requires a manual update.

Agent jobs arrive with the next authenticated report. A random receipt authorizes progress only for that job. Installations run one at a time and a failure stops the queue. The helper checks for a fresh report from the expected revision and, where applicable, the running server commit. Failed restarts or missing health confirmation trigger an attempt to restore the prior Git commit. Back up the database before upgrading. Code rollback cannot undo database migrations or recover a machine that loses power.

History and job state live in a separate SQLite file next to the dashboard database with a `.updates` suffix. Queued installs expire after an hour. Checks and active installs time out after 15 minutes without progress.

## Choosing the branch

**Settings → Software updates → Update branch** picks the branch that releases come from. The default is `main`. The list is what the dashboard's own checkout sees on its Git origin, and **Refresh list** asks again. The same branch applies to the dashboard and to every agent.

A branch is only a place to look. A version is offered when its signed tag is in that branch's history, so tag a commit on the branch you want to ship from (for example `v1.3.0` on `dev`). A tag made on `dev` is never offered to a machine following `main` until the commit reaches `main`. Signatures are checked as always: a lightweight tag, or one signed by a key that is not trusted (an upstream project's release, say), is passed over for the next newest.

When the branch changes, the checks made for the old one are forgotten and every machine is checked again. An install in progress blocks the change. A machine that is behind the new branch's release moves to it and then follows it, as a local branch of the same name. The checkout is only ever moved forward: if the branch is behind this machine, or has diverged from it, the update is refused and the machine has to be switched by hand. If the new version does not come up healthy, the machine goes back to the branch and commit it was on.

Machines running an updater from before this option only follow `main`. While another branch is chosen, their checks are refused with a message saying so; update them by hand once.

## Following a fork or a development branch

1. Point the checkout's `origin` at the repository releases are published from, and keep the checkout on a branch, clean.
2. Make an SSH key to sign releases with and keep its private half off the machines being updated. Put the public half where the updater reads trusted signers: `~/.config/wyrmwatch/allowed_signers` of the user the dashboard runs as (`/etc/wyrmwatch/allowed_signers` on Linux, `%ProgramData%/Wyrmwatch/allowed_signers` on Windows), in the format `release-key ssh-ed25519 AAAA...` with a `namespaces="git"` option as in `scripts/release_signers`. This takes precedence over the signers file shipped in the checkout, which belongs to the upstream project.
3. Choose the branch under Software updates, tag a commit on it with `git tag -s`, push the tag, and use **Check all**.
