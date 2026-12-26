# Roadmap

The aim is to make Wyrmwatch configurable from the browser, so that someone else can set it up without editing files or code, and to
watch the server hardware underneath.

## Done

- A phone code (TOTP) to change or delete anything, locking again after a few minutes without use, and a
  configurable sign-in length (Settings, Sign-in and lock). Lost phone: `backend/lock_reset.py` on the server.
- Pushover as a notification channel.
- A Files page for admins: browse, copy, move, upload, download, rename, trash, empty recycle bins.
- Settings: edit the monitored services (no file editing, no restart).
- Settings: the electricity price (it was built in).
- Power draw from the machine's own power meter where it has one.
- A gateway error (502, 503, 504) counts a service as down.
- Plex: what is playing (direct or transcoded, local or remote) and what was added, on the Media page.
- Tdarr: queued health checks that no worker is set to run no longer count as files waiting.
- A newly connected app is added to the Services list by itself.
- Software updates: a branch selector (Settings, Software updates). Releases are signed tags in that branch's
  history; the dashboard and each agent follow it. Fork setup: docs/REMOTE_UPDATES.md.
- The Overview is the front page and the configurable dashboard: named groups of tiles in five sizes, an
  edit mode, a side panel per tile, one saved layout for all screens. Every part of the page (the five
  figures, the charts, the history range, the device cards) is a tile that can be hidden, moved or resized,
  and a group chooses how wide its columns are. The Dashboard page is gone; its address leads here.
- The menu fits any window width, and Settings uses a wide screen.
- The new agent, first version (Settings, New agent): it joins over TLS 1.3 after you approve it; reads sensors,
  the management controller, power, processor, memory, storage, network and expansion cards, each a module with
  its own switch and interval; the readings you choose, found by filter and group, are saved and are held by the
  agent while the dashboard is away. The other pages still show the classic agent's figures.

## Next: dashboard tiles

Design each one before building it. How to add a kind of tile: the top of `frontend/js/dashboard-tiles.js`.

- [ ] A device tile for one machine, like the card on the Devices page: compressed or full, details in the side panel.
- [ ] App tiles with an up/down light, from the monitored services.
- [ ] Choose what a tile shows, to cut the repeats between figures, charts and cards: which machines the
      charts and the device cards cover, which figures a device card carries.
- [ ] A layout per account, as well as the shared one.

## Next: a new agent

A compiled agent (Rust) that discovers the hardware, reports what it found and collects only what the dashboard
turns on, plus a separate poller for devices that cannot run an agent (a NAS, UPS cards). It will live in its
own repository, `wyrmwatch-agent` (Apache-2.0). Plan and open decisions: `docs/AGENT_PLAN.md`.

- [ ] Phase 0: record versions and layout of the test machines (an HPE ProLiant, a Synology NAS, a Pi, a Windows
      PC) and capture test fixtures from them. The ProLiant (read from the inside, iLO sensors in-band) and the
      Synology are done; the Pi and the Windows PC are not.
- [x] Phase 1: the sensor model, new agent endpoints, enrolment and the agents' settings.
- [ ] Drive health (SMART), then graphics cards (Intel, AMD, NVIDIA).
- [ ] Events and inventory, with the first module that has some.
- [ ] The Overview, Devices and Health pages show the new agent's readings.
- [ ] A detailed Network page (per-interface figures, errors, latency, connections).

## Next: configurable from the browser

- [ ] Files page folders in Settings, asking for the password again on saving.
- [ ] Hide the pages you do not use (navigation is written into every page today).
- [ ] Alert thresholds in Settings (CPU, memory, temperature, disk; built in today, see `frontend/js/config.js`
      and `backend/alerting.py`).
- [ ] The new agent's sensors: choose which to show, ignore or alarm on. The dashboard raises its own alarms,
      with thresholds that can start from the limits the hardware reports.
- [x] Tracking: choose which of a machine's readings are saved over time, up to a limit set in Settings. Every
      other reading is shown live and never saved.
- [ ] Agent modules ([plan](docs/AGENT_PLAN.md), section 4a): a switch and interval per machine are done; private
      modules that must also be allowed on the machine itself are not.
- [ ] A first-run setup: admin account, price, notifications, first services.
- [ ] Adding a machine from the browser: show the exact agent install command.

## Next: watching the hardware

- [ ] ZFS pool and mdadm array health, with alerts.
- [ ] Hardware RAID controller health.
- [ ] Server sensors through the management controller: power supplies, fans, temperatures.
- [ ] A picture of each machine with its sensors where they physically sit, in the spirit of HPE iLO's
      temperature view: a semi-3D sketch or your own photo, a pin per sensor, its reading in a pop-up. Needs
      sensor ids that do not change (the new agent's do not). The iLO's Redfish answers appear to carry a
      position for each temperature sensor (`LocationXmm`, `LocationYmm`), which could place the first pins;
      not yet checked on a real one, and it is not something the agent's in-band IPMI reading gives.
- [ ] A SABnzbd panel.
- [x] Reporting from a machine that should only reach `/api/report` (an internet-facing VPS):
      `HOMELAB_REPORT_ONLY` (DEPLOYMENT_GUIDE section 4).

## Smaller things

- [ ] Files page: view and edit text files, download a folder, show running jobs after a reload.
- [ ] Two tests fail on Windows only (a text encoding, and replacing a mapped file); `test_restore.py` needs Linux.
- [ ] A backup of the dashboard's own database by default.
