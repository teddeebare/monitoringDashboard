# Roadmap for this fork

This fork of [Muhammad's Wyrmwatch](https://github.com/mhaziq007/monitoringDashboard) aims to make it
configurable from the browser, so that someone else can set it up without editing files or code, and to
watch the server hardware underneath.

## Done

- Pushover as a notification channel.
- A Files page for admins: browse, copy, move, upload, download, rename, trash, empty recycle bins.
- Settings: edit the monitored services (no file editing, no restart).
- Settings: the electricity price (it was built in).
- Power draw from the machine's own power meter where it has one.
- A gateway error (502, 503, 504) counts a service as down.
- Plex: what is playing (direct or transcoded, local or remote) and what was added, on the Media page.

## Next: configurable from the browser

- [ ] Files page folders in Settings, asking for the password again on saving.
- [ ] Hide the pages you do not use (navigation is written into every page today).
- [ ] Alert thresholds in Settings (CPU, memory, temperature, disk; built in today, see `frontend/js/config.js`
      and `backend/alerting.py`).
- [ ] A first-run setup: admin account, price, notifications, first services.
- [ ] Adding a machine from the browser: show the exact agent install command.

## Next: watching the hardware

- [ ] ZFS pool and mdadm array health, with alerts.
- [ ] Hardware RAID controller health.
- [ ] Server sensors through the management controller: power supplies, fans, temperatures.
- [ ] A SABnzbd panel.
- [ ] Reporting from a machine that should only reach `/api/report` (an internet-facing VPS).

## Smaller things

- [ ] Files page: view and edit text files, download a folder, show running jobs after a reload.
- [ ] Two tests fail on Windows only (a text encoding, and replacing a mapped file); `test_restore.py` needs Linux.
- [ ] A licence file: the README says MIT, but there is no `LICENSE`. A question for Muhammad.
- [ ] A backup of the dashboard's own database by default.
