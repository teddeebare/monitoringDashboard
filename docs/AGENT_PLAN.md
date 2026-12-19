# Plan: a new agent that discovers hardware and is configured from the dashboard

Status: a plan, nothing built. It is written to be argued with. Section 9 lists what is decided and what is open.

## 1. Why

The agent in `agent/agent.py` (the *classic* agent) was written for the hardware its author had. It is Python
and `psutil`, about 1,700 lines, and it reports one fixed set of figures every 5 seconds. That works well for
those machines. It falls short for a home lab that is not uniform:

- **What it can see is fixed in code.** Each new sensor, controller or appliance is a code change to the agent,
  the server and the pages.
- **The network is one number.** The agent reports total bytes in and out for the machine. There are no
  per-interface figures, no errors or drops, no link state, no latency or loss, no connections.
- **Commercial hardware is out of reach.** Dell iDRAC, HPE iLO and IPMI sensors, hardware RAID, SMART,
  UPSes and a Synology NAS are not read.
- **It needs Python and a virtual environment on every node.** That is awkward on Windows, a small VPS, a Pi
  or an appliance.
- **Everything runs as soon as it is installed.** There is no way to choose what an agent collects.

Speed is not the reason. Measured on a 48-thread server, the classic agent uses about 30 MB of memory and 1 to
2 percent of one core, most of it spent starting other programs (`docker`, `nvidia-smi`, `systemctl`). A compiled
agent saves perhaps 20 MB a node. That helps on a small VPS and not on a server. The reasons that matter are
coverage, distribution and control.

## 2. What it should do

1. **Discover.** After install, walk the machine and list every sensor, device and counter it can read.
2. **Wait.** Report what it found and do nothing else until the dashboard says what to collect.
3. **Collect what it is told, at the interval it is told.** Nothing more, nothing fixed in code.
4. **Poll things that cannot run an agent.** Management controllers, UPS network cards, switches and NAS
   boxes are read over the network by a nearby agent.
5. **Keep working when the dashboard is away,** and send what it missed afterwards.
6. **Be small and safe.** One static file per platform, no runtime, no inbound ports, least privilege.

## 3. Language: Rust

Rust fits a long-running agent that reads hardware. It has no garbage collector and no runtime, so memory use is
small and steady. Its compiler rules out the memory bugs (use after free, data races) that plague this kind of
program in C. Static builds for `x86_64`, `aarch64` and `armv7` are routine, and a stripped agent is a few
megabytes. The `sysinfo`, `procfs`, `nix`, `windows`, `nvml-wrapper`, `bollard` (Docker) and SNMP/HTTP crates
cover most of what is needed. Where there is no crate, a collector can call the same command-line tool the
classic agent does, as a fallback.

Honest limits: Rust does not make logic errors or slow leaks (a cache that only grows) impossible, only memory
corruption. It is slower to write than Go, and its hardware crates are fewer. The design below keeps each
collector small and separate so one awkward driver does not hold up the rest.

The agent lives in its own repository, in the maintainer's GitHub, linked from here, so that anyone can use it
without the dashboard and the dashboard does not carry its build. Crate layout (a Cargo workspace), so the core
can be reused outside this project:

- `core`: the sensor model, scheduler, buffer, transport, configuration and self-update. No hardware code.
- `collectors/*`: one crate per source (`hwmon`, `smart`, `net`, `docker`, `ipmi`, `redfish`, `snmp`, `ups`, ...).
- `agent`: the binary that wires them together; `simulator`: a fake agent for testing the server and pages.
  The protocol description and its test fixtures live here too. This repository keeps a small simulator of its
  own for the dashboard's tests.

## 4. The data model

Everything the agent reads is a **sensor**. There are no special cases for CPU or memory in the protocol.

```
sensor   id        stable text, see below
         kind      temperature | fan | voltage | current | power | energy | percent | bytes | rate |
                   count | state | text | ...
         unit      C, rpm, V, A, W, Wh, %, B, B/s, ...
         label     "Package id 0", "Fan 2", "WAN", "Disk sda"
         source    which collector, and where on the device it came from
         device    the thing it belongs to: the machine, a disk, a NIC, a PSU, a UPS, a BMC
         type      gauge (a value now) | counter (only grows; the server works out the rate) |
                   state (one of a fixed set, with a severity per state) | text
```

**Stable ids.** Kernel numbering is not stable: `hwmon0` and `hwmon1` swap between boots. An id is built from
what the sensor is, not where the kernel put it: `hwmon:coretemp:Package id 0:temp1_input`,
`smart:<disk serial>:temperature`, `net:eth0:rx_errors`, `redfish:<bmc>:PSU1:input_watts`.

**Counters are sent raw.** A counter (bytes on an interface, errors) is reported as its running total and the
server works out the rate. A missed report then loses no data, only resolution.

**Inventory is separate from samples.** What exists (the catalogue) changes rarely and is sent when it changes.
Readings are sent often.

The classic agent's reports are mapped onto the same model by the server (section 6), so the pages need only
one model.

## 5. Sources to cover

Local sources, read by the agent on the machine. Linux first; Windows and Pi follow.

| Area | Sources |
|---|---|
| CPU, memory, load, uptime | `/proc`, `/sys`, cpufreq; Windows performance counters |
| Temperatures, fans, voltages, currents, power | `hwmon`, thermal zones, `powercap`/RAPL; Windows via sensor APIs where the machine allows |
| Disks | `/sys/block`, SMART over ATA and NVMe, I/O counters, filesystems and mounts |
| Storage layers | mdadm, ZFS (pool and ARC), btrfs, LVM; hardware RAID via vendor tools or the BMC |
| Network | per interface: throughput, packets, errors, drops, link speed and state, MTU; routes; connection counts by state; listening ports; latency and loss to the gateway, the internet and chosen peers; Wi-Fi signal |
| GPUs and accelerators | NVIDIA through NVML; AMD and Intel through sysfs; edge AI and vision accelerators through their sysfs or vendor tools |
| Power and UPS | `power_supply`; UPSes through NUT, apcupsd or USB |
| Containers and services | Docker and Podman over the socket; systemd failed units; Windows services |
| Single-board and edge | Raspberry Pi throttling and voltage flags; other ARM boards' sysfs |
| Platform | pending OS updates and reboot flags (as the classic agent does) |

Remote sources, read over the network by an agent chosen as the **collector** for that network:

| Source | How |
|---|---|
| Dell iDRAC, HPE iLO and other BMCs | Redfish over HTTPS (temperatures, fans, PSUs, drives, memory health, logs); IPMI over LAN as the fallback; local IPMI where the machine has it |
| Synology NAS | SNMP with the Synology MIB (system and disk temperature, fans, power, RAID and disk health, UPS). Better still an agent on the NAS itself (section 8) |
| UPS network cards, switches, access points | SNMP |
| The OpenWrt router | already read by the server; later moved onto the same model |

A **collector** is an ordinary agent that is also told, in the dashboard, "ask these addresses questions as
well". It is how a management controller, a UPS card or a switch, which cannot run an agent, gets read. Each
remote target has a *polled by* setting in the dashboard: an agent on a machine that can reach it, or the
dashboard server itself. Management controllers are often on their own network, so the server cannot always
reach them.

Remote credentials are secrets. See section 7.

## 6. How data moves

The agent only makes outbound requests. There are no inbound ports. It keeps working on private HTTP, as the
classic agent does, and it works behind a reverse proxy.

**States.** An agent is always in one of these, and the dashboard shows which:

1. **Pending**: it has contacted the dashboard and is waiting for an admin to approve it. It sends only a
   heartbeat and its identity.
2. **Discovered**: approved. It has walked the hardware and sent the catalogue. It collects nothing yet.
3. **Configured**: the admin has chosen sensors and intervals in the dashboard (or applied a profile).
4. **Running**: it collects and sends. The admin can pause it, which returns it to Discovered.

Always on, in every state: a heartbeat, its version and capabilities, its own health, and update checks.
Without that the dashboard could not tell "not started" from "broken".

**Messages**

| Direction | What | When |
|---|---|---|
| agent to dashboard | heartbeat: version, state, config revision, self-health | every 30 s |
| agent to dashboard | catalogue: every sensor and device found, with a hash | on first run, on change, on request |
| agent to dashboard | sample batches: `[id, time, value]` grouped by sensor | every 10 to 15 s, each sensor at its own interval |
| dashboard to agent | configuration: sensors on, interval each, collector jobs (remote targets), secrets sealed for this agent | when it changes; the agent asks for it with its heartbeat |
| dashboard to agent | commands: re-scan, pause, check now, update | with the heartbeat reply |

**Transport.** JSON over HTTP(S) POST, compressed, in batches. It is the simplest thing that works through
proxies and signed private HTTP, it is easy to read when something goes wrong, and at homelab scale it is
cheap. A binary format or a streaming connection can come later without changing the model.

**Not losing data.** The agent keeps a bounded on-disk buffer (for example 24 hours). If the dashboard is
unreachable it keeps collecting and sends the backlog afterwards with the original timestamps. The dashboard
ignores a sample it already has.

**Storage on the dashboard.** Every enabled sensor at a short interval would grow the database quickly, so
each sensor has its own interval and the history is thinned as it ages. Defaults, all changeable in Settings:

| Kept for | Resolution |
|---|---|
| 24 hours | every sample, at the sensor's own interval (5 to 60 s) |
| 7 days | 5-minute averages (the range 2 to 5 minutes is a setting) |
| 30 days | hourly averages |

Averages keep the minimum and maximum as well, so a short spike is still visible a week later. As a guide,
5 machines with 100 sensors each, sampled every 30 s, is about 1.4 million rows a day before thinning. The
history sits in a database file of its own (as the update history does), so pruning it does not touch the
main one. The Overview tiles show sensors the admin has enabled.

**Configuration in the app.** Settings gains an Agents page: pending agents to approve, and for each agent its
catalogue grouped by device and kind. Tick what to collect, set the interval and, later, alert thresholds.
Because ticking hundreds of boxes per machine would be tedious there are **profiles**: a recommended set (CPU,
memory, disks, network, temperatures) applied in one click, saved sets, one set applied to many machines, and
an optional rule "also enable new sensors of this kind".

**Compatibility with the classic agent.** Two options were considered:

- *Extend the classic report.* Smallest change, but the report is one fixed JSON object, and the classic
  agent cannot be configured or told to wait.
- *A new protocol beside it.* More work, and the right shape for the model above. **Recommended.**

The new protocol gets its own endpoints (`/api/agent/v2/...`). `/api/report` is left exactly as it is, so
every classic agent keeps working untouched. The server converts a classic report into sensors so the pages
use one model, and Settings shows each machine's agent type. A setting to accept new-protocol agents is off
until the server side is ready.

## 7. Security

- **Enrolment.** Each agent makes its own key pair at install and presents the public half. An admin approves
  it in the dashboard. After that the shared agent key is not needed, so one stolen key cannot impersonate
  every machine.
- **Secrets.** BMC, SNMP and UPS credentials are sent to the one agent that needs them, sealed to that agent's
  key, so they are safe even over plain private HTTP. They are stored encrypted on the dashboard (the router
  password is stored plainly today).
- **Configuration is signed** by the dashboard and checked by the agent, so a machine in the middle cannot
  change what an agent runs.
- **Least privilege.** Reading most sensors needs little. Where root is needed (SMART, IPMI) the Linux unit
  grants those capabilities and sandboxes everything else instead of running a root process with no limits.
- **Signed releases.** The agent runs as root on every machine, so it must only ever install a file you made.
  You sign each release with your private release key, kept on your own machine and not in the build system.
  Every agent carries the matching public key and refuses a file whose signature does not check, whoever
  delivered it, including the dashboard. A stolen dashboard cannot then push code to your machines. The key
  should have a passphrase before the first agent release, because whoever holds it can run code as root on
  every agent.
- **Collectors run no command from the dashboard.** The dashboard picks from a fixed list of what the agent can
  read; it cannot send the agent a shell command.

## 8. Platforms

| Target | Notes |
|---|---|
| Linux `x86_64`, `aarch64`, `armv7` | static musl builds; systemd unit with a hardened sandbox |
| Raspberry Pi and custom ARM hardware | the `aarch64` and `armv7` builds; board-specific collectors added as needed |
| Windows | a service; performance counters and WMI; sensors beyond that depend on the hardware and drivers |
| VPS | the Linux build; small footprint matters most here |
| Synology | DSM is Linux (x86_64 or ARM, depending on the model). A static binary run as root from the Task Scheduler is the practical route, since DSM 7 packages cannot easily run as root. SNMP from a collector is the fallback and needs no install. |
| Docker host | runs as a normal host agent; container figures come from the socket |
| macOS | out of scope for now |

**Updates.** The classic agent updates by `git pull`. A binary cannot, so the new agent updates from signed
release files. The signing key and the trusted-signers file are the ones already used for dashboard releases.
The dashboard can cache the release file and serve it, so an agent on an isolated network needs no internet.
Updates keep the safety of the existing flow: verify, replace, restart, and roll back if the health check
fails. It appears in the same Settings page as the classic agent's updates.

## 9. Decisions

Made:

- **Its own repository** for the agent only, in the maintainer's GitHub and linked both ways with this one.
  The dashboard side stays in this repository; the protocol is described in the agent repository.
- **Open to everyone.** Anyone, upstream included, may use and build on it.
- **Retention:** the defaults in section 6, set in Settings.
- **Signing:** the existing release key and trusted-signers file, extended to agent releases (section 7).
- **Collector roles:** a *polled by* setting per remote target (section 5). The default is an agent on the same
  machine as the thing polled, or on the same network.
- **Hardware order:** an HPE ProLiant with iLO, then a Synology NAS, then a Raspberry Pi, then Windows and
  generic Linux PCs. IPMI and the rest near the end (section 10).

Still open:

1. **The licence** for the agent repository. Since it is meant to be used freely, a permissive one is the fit.
   `MIT OR Apache-2.0` is the usual choice for Rust projects (the Apache half adds a patent grant).
2. **The name** of the repository.
3. **Retention** may need tuning once real figures exist.

## 10. Phases

Sizes are small (S, days), medium (M, a couple of weeks) and large (L, a month or more) of focused work.
Nothing here is scheduled.

| # | Phase | Result | Size |
|---|---|---|---|
| 0 | **Inventory.** The test machines are known (a Windows PC, a Raspberry Pi, a Synology NAS, and an HPE ProLiant DL380 Gen9 with iLO 4 running Ubuntu). Still to record for each: firmware and OS versions, CPU architecture, network layout, which management interfaces answer. Capture sample `/sys` and `/proc` trees and iLO and SNMP responses as test fixtures. | A short list per machine and fixtures for tests | S |
| 1 | **Model and server side.** Sensor model, v2 endpoints, enrolment and approval, storage with the retention above, classic-report adapter, a simulator. Settings gets the Agents page. | The dashboard can enrol and configure a fake agent, and shows classic agents through the same model | L |
| 2 | **Agent core**, Linux `x86_64` first. `core` crate, discovery to catalogue, configuration, scheduler, buffer, transport, service unit. Basic collectors (CPU, memory, disks, network totals, `hwmon`). Installed by hand until phase 6. | A real agent that enrols, waits, is configured and runs on the ProLiant | L |
| 3 | **iLO.** Redfish against iLO 4: temperatures, fans, power supplies and draw, drives, memory and processor health, logs. Credentials for a read-only iLO user, sealed to the collector. Checked against the actual firmware: iLO 4 supports Redfish only from firmware 2.30, and some data sits in HPE's own extension. | The ProLiant's hardware health in the dashboard | M |
| 4 | **Synology.** SNMP with the Synology MIB from a collector (needs no install), then an agent on the NAS as a static binary for what SNMP does not give. Temperatures, fans, power, volumes and RAID, disk health, UPS. | The NAS in the dashboard | M |
| 5 | **Network detail.** Per-interface counters, errors, link state, latency and loss, connections; the Network page uses them. | The page the roadmap asks for | M |
| 6 | **Release pipeline.** Cross-compiled builds from CI, signed by hand with the release key, installers, update flow with verification and rollback. | One command installs or updates the agent; agents refuse anything unsigned | M |
| 7 | **Raspberry Pi.** The `aarch64` and `armv7` builds, Pi-specific sensors (throttling, voltage). | A Pi that reports like any other node | S |
| 8 | **Parity and PCs.** Windows service and generic Linux PCs; Docker, GPU, Tailscale (local socket, not the command), power, pending updates, VPN leak checks, systemd units, so the classic agent can retire. | Run both on one machine and compare | L |
| 9 | **The rest**, as wanted: IPMI, UPSes (NUT, apcupsd, SNMP cards), ZFS, mdadm and hardware RAID, accelerators. Then **retire the classic agent** after a release or two with both running. | Each source with fixtures and tests | L |

Phases 1 and 5 need no Rust. The server and the Network page can be built against the simulator first, and a
classic agent can be given a few extra network figures sooner if the page is wanted before the new agent.

## 11. Targets

Measured on the default profile, per machine, and checked in CI:

- under 10 MB resident, under 0.5 percent of one core on average;
- an agent that is paused or unconfigured costs almost nothing;
- a 24-hour outage loses no samples;
- adding a source means adding one collector crate and a fixture, with no change to the protocol, the server
  or the pages.
