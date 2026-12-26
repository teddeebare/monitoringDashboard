# Plan: a new agent that discovers hardware and is configured from the dashboard

Status: a plan, partly built (the agent reads a Linux machine's hardware, joins over HTTPS and reports live). It is written to be argued with. Section 9 lists what is decided and what is open.

## 1. Why

The agent in `agent/agent.py` (the *classic* agent) was written for the hardware its author had. It is Python
and `psutil`, about 1,700 lines, and it reports one fixed set of figures every 5 seconds. That works well for
those machines. It falls short for a home lab that is not uniform:

- **What it can see is fixed in code.** Each new sensor, controller or appliance is a code change to the agent,
  the server and the pages.
- **The network is one number.** The agent reports total bytes in and out for the machine. There are no
  per-interface figures, no errors or drops, no link state, no latency or loss, no connections.
- **Commercial hardware is out of reach.** Dell iDRAC, HPE iLO and IPMI sensors, hardware RAID, UPSes
  and a Synology NAS are not read, and drives only through `smartctl`.
- **It needs Python and a virtual environment on every node.** That is awkward on Windows, a small VPS, a Pi
  or an appliance.
- **Everything runs as soon as it is installed.** There is no way to choose what an agent collects.

Speed is not the reason. Measured on a 48-thread server, the classic agent uses about 30 MB of memory and 1 to
2 percent of one core, most of it spent starting other programs (`docker`, `nvidia-smi`, `systemctl`). A compiled
agent saves perhaps 20 MB a node. That helps on a small VPS and not on a server. The reasons that matter are
coverage, distribution and control.

## 2. What it should do

1. **Discover.** After install, walk the machine and list every sensor, device and counter it can read.
2. **Offer.** Report which of its modules can run there. Nothing private runs until it is allowed (section 4a).
3. **Run what is switched on,** each part at its own rhythm. The dashboard chooses which readings are tracked.
4. **Stay local.** An agent reads the machine it is installed on and nothing else. It never goes looking for
   other machines. Devices that cannot run an agent are read by a separate poller program (section 5).
5. **Keep working when the dashboard is away,** and send what it missed afterwards.
6. **Be small and safe.** One static file per platform, no runtime, no inbound ports, least privilege.

## 3. Language: Rust

Rust fits a long-running agent that reads hardware. It has no garbage collector and no runtime, so memory use is
small and steady. Its compiler rules out the memory bugs (use after free, data races) that plague this kind of
program in C. Static builds for `x86_64`, `aarch64` and `armv7` are routine, and a stripped agent is a few
megabytes. So far the collectors read the kernel directly and use none of the hardware crates there are, which
keeps them small and their behaviour our own. A module runs another program only where nothing else can answer
(section 4a).

Honest limits: Rust does not make logic errors or slow leaks (a cache that only grows) impossible, only memory
corruption. It is slower to write than Go, and its hardware crates are fewer. The design below keeps each
collector small and separate so one awkward driver does not hold up the rest.

The agent lives in its own repository, `wyrmwatch-agent`, on teddeebare's GitHub, linked from here, so that
anyone can use it without the dashboard and the dashboard does not carry its build. It is licensed under
Apache-2.0. Crate layout (a Cargo workspace), so the core
can be reused outside this project:

- `core`: the sensor model, how collectors are run, and the agent's states. No hardware code.
- `link`: the machine's key, TLS to one certificate, and signed requests.
- `collectors/*`: one crate per source (`hwmon`, `powercap`, `ipmi` (in-band only), `system`, `disk`, `net`; more
  to come).
- `agent`: the binary that wires them together. The protocol description and the recordings of real machines that
  the tests read live here too.

The poller (section 5) is its own repository, `wyrmwatch-snmpagent`, which depends on `wyrmwatch-core` so that
both speak the same format. The repositories are
[wyrmwatch-agent](https://github.com/teddeebare/wyrmwatch-agent) and
[wyrmwatch-snmpagent](https://github.com/teddeebare/wyrmwatch-snmpagent).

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

## 4a. Modules: choosing what an agent does

There is far more on a running machine than one fixed report, and much of it does not need constant figures. So
the agent is made of **modules**, and each one says:

- whether it can run on this machine, and if not, why;
- what it needs, such as root or a driver;
- its rhythm (below);
- what it costs, as timed by the agent itself;
- whether what it reads is private;
- whether it is on by default.

Modules are compiled into the agent and switched on or off. There are no loadable plugins: outside code in a
program running as root is too big a risk. Anyone wanting something else writes their own agent against the
protocol.

**Choosing** happens at two levels:

1. Which modules run on a machine, and how often: Settings → New agent.
2. Within a module, each reading is **tracked** (stored, up to a limit per machine), **live** (shown, never
   saved) or **ignored** (not built). They are found there by filtering on module and type, grouped by device.

A private module must also be allowed on the machine itself, by someone with root there, so a dashboard that has
been taken over cannot switch it on.

| Module | What it reads | Default | Built |
|---|---|---|---|
| sensors | temperatures, fans, voltages (`hwmon`) | on | yes |
| power | energy counters (RAPL), batteries | on | counters only |
| management controller | iLO, iDRAC or BMC over IPMI, and its event log | on | not the log |
| processor | time in each mode, clocks, throttling, load | on | yes |
| memory | use, and errors on each module | on | yes |
| storage | drive traffic, RAID, ZFS, filesystems, how fast network shares answer | on | not the shares |
| network | traffic, errors, links, TCP and UDP counts | on | yes |
| drive health | SMART and NVMe wear, SAS link errors, drive bay fault lights | on | no |
| network cards | driver and firmware, duplex, below top speed, the driver's error counters, optics, bonds and VLANs | on | no |
| expansion cards | PCI Express errors and link speed | on | errors only |
| graphics | NVIDIA, Intel and AMD: load, memory, video encoder and decoder load, temperature, power | on | only what `hwmon` shows |
| inventory | BIOS and firmware versions, memory modules, serial numbers | on | no |
| system health | failed services, reboot needed, whether the clock is in sync | on | no |
| updates | operating system updates waiting | on | no |
| kernel errors | disk errors, link resets, processor faults, overheating | on | no |
| workloads | processor, memory and disk used by each service and container, from the kernel | off, private | no |
| processes | the busiest, and any that are stuck | off, private | no |

**Rhythms.** Not everything is a figure to send every few seconds. Built so far: an interval for each module,
from 10 seconds to an hour, and everything while someone is looking.

| Rhythm | For | Examples |
|---|---|---|
| every 10 seconds | figures that keep moving | temperatures, load, traffic |
| hourly or daily | slow to change, or costly to read | drive health, updates |
| when it changes | facts and states | firmware, link speed, failed services |
| as it happens | events | a kernel error, a drive removed |
| while someone is looking | bulky or private | processes, detail for each container |

A reading that is not tracked is only needed while someone is looking, so it is sent then and not otherwise. That
is also what keeps traffic small: every reading of a large server, every 10 seconds, is about 0.7 GB a day.

**Silence must not look like all is well.** The agent checks in every 10 seconds, every figure shows when it was
last read, a change or an event is kept until the dashboard confirms it has it, and anything serious is sent at
once, whatever its module's rhythm.

**Three kinds of data.** *Readings* are figures at a time. *Inventory* is facts that rarely change, and a change
is itself worth noting (a drive was replaced). *Events* are things that happened, with a time, a severity and the
device. Only tracked readings are stored; events and changes of inventory are stored too, for a time set in
Settings (proposed).

**Other programs.** Modules read the kernel and the hardware directly and run nothing. The exception known so far
is updates, which only the package manager can answer. A module may run a program only when the program and its
arguments are fixed in the module's own code; nothing from the dashboard or a file becomes part of the command
(proposed).

**Graphics cards.** NVIDIA matters because it is in common use. Its driver puts
nothing in `hwmon`: the figures come from NVIDIA's library (NVML) or its `nvidia-smi` tool. A static binary
cannot load that library, so the module runs `nvidia-smi` with a fixed query, once, left running, which makes it
the second case of running a program. Intel's video engine load, which is what transcoding uses, can be read from
the kernel's performance counters. NVIDIA support needs recordings from a machine that has one.

**Order.** The framework came first: modules declared and chosen, and their rhythms (built). Events and
inventory are built with the first module that has some: drive health, then kernel errors, then the rest. Workloads and processes wait until a module can be allowed on the
machine.

## 5. Sources to cover

Local sources, read by the agent on the machine. Linux first; Windows and Pi follow.

| Area | Sources |
|---|---|
| CPU, memory, load, uptime | `/proc`, `/sys`, cpufreq; Windows performance counters |
| Temperatures, fans, voltages, currents, power | `hwmon`, thermal zones, `powercap`/RAPL; Windows via sensor APIs where the machine allows |
| Server management controller, from inside | the IPMI device (`/dev/ipmi0`): temperature probes, fans, power supplies, power draw, event log; the iLO driver (`hpilo`) on HPE; `acpi_power_meter` |
| Disks | `/sys/block`, SMART over ATA and NVMe, I/O counters, filesystems and mounts |
| Storage layers | mdadm, ZFS (pool and ARC), btrfs, LVM; hardware RAID via vendor tools or the BMC |
| Network | per interface: throughput, packets, errors, drops, link speed and state, MTU; routes; connection counts by state; listening ports; latency and loss to the gateway, the internet and chosen peers; Wi-Fi signal |
| GPUs and accelerators | NVIDIA through NVML; AMD and Intel through sysfs; edge AI and vision accelerators through their sysfs or vendor tools |
| Power and UPS | `power_supply`; UPSes through NUT, apcupsd or USB |
| Containers and services | Docker and Podman over the socket; systemd failed units; Windows services |
| Single-board and edge | Raspberry Pi throttling and voltage flags; other ARM boards' sysfs |
| Platform | pending OS updates and reboot flags (as the classic agent does) |

Devices that cannot run an agent are **polled devices**. A second small program, the **poller**, reads them over
the network and sends what it reads to the dashboard in the same format an agent uses:

| Source | How |
|---|---|
| Dell iDRAC, HPE iLO and other BMCs, over the network | IPMI over LAN or Redfish over HTTPS. Not needed when the agent runs on the machine itself (above); for machines that cannot, or for a controller whose host has no agent. Low priority. |
| Synology NAS | SNMP with the Synology MIB (system and disk temperature, fans, power, RAID and disk health, UPS), with nothing installed on the NAS. An agent on the NAS itself follows (section 8) and sees more. |
| UPS network cards, switches, access points | SNMP |
| The OpenWrt router | read by the dashboard server today; it may move to the poller later |

A polled device is set up in Settings (its address and credentials). The poller walks it, lists what it found,
and the admin ticks what to keep, exactly as for an agent: the same catalogue, the same sensors, the same
retention, the same tiles.

The poller is separate from the agent on purpose. The agent reads one machine, as root where it must, and
nothing else. The poller reads other devices, needs no privilege (outgoing SNMP is a plain network request),
and holds the credentials for them. Each does one job and is small enough to lock down tightly. The poller is
a Linux service with its own unprivileged user, a read-only filesystem, no access to the rest of the machine
and a periodic restart, so a fault in it clears itself. It enrols with the dashboard and appears in Settings
like an agent. One runs beside the dashboard, and another can run on any machine inside a network the
dashboard cannot reach (a management VLAN, say), which is how such a network is covered.

The dashboard server therefore only stores and organises data, and the pages only read it. The server's own
probes of apps and the router are unchanged and may move to the poller later.

The credentials a polled device needs are secrets. See section 7.

## 6. How data moves

The agent only makes outbound requests. There are no inbound ports. It always uses HTTPS, to a port of the
dashboard's own.

**States.** An agent is always in one of these, and the dashboard shows which:

1. **Pending**: it has contacted the dashboard and is waiting for an admin to approve it. It sends only a
   heartbeat and its identity.
2. **Discovered**: approved. It has walked the hardware and sent the catalogue. It collects nothing yet.
3. **Configured**: the admin has chosen sensors and intervals in the dashboard (or applied a profile).
4. **Running**: it collects and sends. The admin can pause it, which returns it to Discovered.

With modules on by default (section 4a) an approved agent can start at once, so states 2 and 3 may fold into one.

Always on, in every state: a heartbeat, its version and capabilities, its own health, and update checks.
Without that the dashboard could not tell "not started" from "broken".

**Messages**

| Direction | What | When |
|---|---|---|
| agent to dashboard | heartbeat: version, state, config revision, self-health | every 30 s |
| agent to dashboard | catalogue: every sensor and device found, with a hash | on first run, on change, on request |
| agent to dashboard | sample batches: `[id, time, value]` grouped by sensor | every 10 to 15 s, each sensor at its own interval |
| dashboard to agent | configuration: sensors on and the interval for each | when it changes; the agent asks for it with its heartbeat |
| dashboard to agent | commands: re-scan, pause, check now, update | with the heartbeat reply |
| agent to dashboard | modules, inventory and events (section 4a) | on change, or as they happen |

**Transport.** JSON over HTTPS, in batches, compressed once that is built. It is the simplest thing that works
through proxies, it is easy to read when something goes wrong, and at homelab scale it is cheap. A binary
format or a streaming connection can come later without changing the model.

**Not losing data.** If the dashboard is unreachable the agent keeps the tracked readings in memory, within a
fixed size, and sends them afterwards with the original timestamps. It writes no readings to disk, so a restart
during an outage loses them. The dashboard ignores a sample it already has.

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

The classic agent's paths are kept for good, not only until the new agent catches up (section 9).

## 7. Security

- **Enrolment.** Each agent makes its own key pair at install and presents the public half. An admin approves
  it in the dashboard. After that the shared agent key is not needed, so one stolen key cannot impersonate
  every machine.
- **Credentials go only to the poller.** SNMP and other credentials for polled devices are stored encrypted on
  the dashboard (the router password is stored plainly today) and sent to the poller that polls that device,
  and to nothing else. An agent never receives one. Where the poller is not on the dashboard's machine they
  travel over HTTPS only.
- **The agent knows its dashboard.** It accepts only the certificate whose fingerprint it was given when it
  joined, so a machine in the middle can neither read nor change what passes.
- **Least privilege.** Reading most sensors needs little. Where root is needed (SMART, IPMI) the Linux unit
  grants those capabilities and sandboxes everything else instead of running a root process with no limits.
- **Signed releases.** The agent runs as root on every machine, so it must only ever install a file you made.
  You sign each release with your private release key, kept on your own machine and not in the build system.
  Every agent carries the matching public key and refuses a file whose signature does not check, whoever
  delivered it, including the dashboard. A stolen dashboard cannot then push code to your machines. The key
  should have a passphrase before the first agent release, because whoever holds it can run code as root on
  every agent.
- **Keys belong to the user.** Agent keys are made at install and can be replaced from the dashboard. The
  dashboard's certificate and its key are the owner's, and nothing is sent to anyone else.
- **Collectors run no command from the dashboard.** The dashboard picks from a fixed list of what the agent can
  read; it cannot send the agent a shell command.

### An agent on the dashboard's own machine

This works over the loopback address (`127.0.0.1`), with HTTPS like any other agent, so there is one code
path and no exception to get wrong. Enrolment still needs an admin's approval. Optionally the agent can use a local socket instead, which lets the dashboard see that the caller is
root on the same machine and approve it automatically; any other local program would still need approval.

## 8. Platforms

| Target | Notes |
|---|---|
| Linux `x86_64`, `aarch64`, `armv7` | static musl builds; systemd unit with a hardened sandbox |
| Raspberry Pi and custom ARM hardware | the `aarch64` and `armv7` builds; board-specific collectors added as needed |
| Windows | a service; performance counters and WMI; sensors beyond that depend on the hardware and drivers |
| VPS | the Linux build; small footprint matters most here |
| Synology | DSM is Linux (x86_64 or ARM, depending on the model). The poller reads it over SNMP first, which needs SNMP switched on in DSM and nothing installed. An agent on the NAS follows, as a static binary run as root from the Task Scheduler, since DSM 7 packages cannot easily run as root. |
| Docker host | runs as a normal host agent; container figures come from the socket |
| macOS | out of scope for now |

**Updates.** The classic agent updates by `git pull`. A binary cannot, so the new agent updates from signed
release files. The signing key and the trusted-signers file are the ones already used for dashboard releases.
The dashboard can cache the release file and serve it, so an agent on an isolated network needs no internet.
Updates keep the safety of the existing flow: verify, replace, restart, and roll back if the health check
fails. It appears in the same Settings page as the classic agent's updates.

## 9. Decisions

Made:

- **Hardware monitoring comes first**, ahead of the other phases.
- **The classic agent's paths stay.** `/api/report` remains supported beside the new protocol, and the classic
  agent is not retired. Other people can then write their own agents, against either one, so both are public
  contracts: each needs a written description and a way to change without breaking an agent someone else wrote.
- **Our own collection code is deliberately self-contained**, although its source is open: clean, minimal code
  written to read as much detail as possible, as accurately as possible. Others extend the system by writing an
  agent against the protocol, not by plugging code into ours.
- **Its own repository** for the agent only, on teddeebare's GitHub and linked both ways with this one.
  The dashboard side stays in this repository; the protocol is described in the agent repository.
- **Open to everyone.** Anyone may use and build on it.
- **Retention:** the defaults in section 6, set in Settings.
- **Encrypted from the start:** HTTPS with TLS 1.3 only, to a certificate the agent is given when it joins.
- **The dashboard chooses.** Only tracked readings are stored; the rest are shown live and never saved.
- **Modules,** each with its own rhythm, chosen for each machine (section 4a).
- **Signing:** the existing release key and trusted-signers file, extended to agent releases (section 7).
- **Agents stay local.** An agent reads only the machine it is on. Reading other devices over the network
  (SNMP for the NAS, later IPMI or Redfish) is a separate program, the poller (section 5), which also runs
  as a locked-down process of its own. The dashboard server stores and organises; the pages read.
- **Licence: Apache-2.0** for the agent repository. It is as permissive as MIT and adds an explicit patent grant
  and clear terms for contributions, which suits a project meant to be reused and contributed to.
- **Repositories: `wyrmwatch-agent`** (the agent and the shared core) **and `wyrmwatch-snmpagent`** (the poller).
- **The first agent runs on the ProLiant itself** and reads the machine's hardware from the inside. That
  includes the iLO's sensors, which the operating system can reach in-band through the IPMI device and the
  `hpilo` driver, so no network path to the iLO is needed. Polling management controllers over the network is
  something commercial tools already do; it stays in the design for people who want it and comes late.
- **Hardware order:** the ProLiant (local sensors, in-band iLO, Smart Array RAID), then a Synology NAS, then a
  Raspberry Pi, then Windows and generic Linux PCs. Network IPMI, Redfish and the rest near the end
  (section 10).

Still open:

1. **Retention** may need tuning once real figures exist.
2. **The poller's SNMP library.** The `snmp2` crate is the likely choice; it has to be checked against what the
   Synology and other devices actually answer. SNMP version 3 is preferred over version 2c, whose community
   string crosses the network in the clear.
3. **Running the package manager** for the count of updates, under the rule in section 4a.
4. **Events:** how long they are kept, and whether the agent must hold unsent ones through a restart.

## 10. Phases

Sizes are small (S, days), medium (M, a couple of weeks) and large (L, a month or more) of focused work.
Nothing here is scheduled.

| # | Phase | Result | Size |
|---|---|---|---|
| 0 | **Inventory.** The test machines are known (a Windows PC, a Raspberry Pi, a Synology NAS, and an HPE ProLiant DL380 Gen9 with iLO 4 running Ubuntu, which will run the first agent). The ProLiant exposes the IPMI device, the `hpilo` driver, a Smart Array controller, two CPU packages, two sets of network ports and an Intel GPU. Still to record for each: firmware and OS versions, CPU architecture, network layout. Capture sample `/sys` and `/proc` trees and iLO and SNMP responses as test fixtures. | A short list per machine and fixtures for tests | S |
| 1 | **Model and server side.** Sensor model, v2 endpoints, enrolment and approval, storage with the retention above, classic-report adapter, polled devices (their configuration and storage), a simulator. Settings gets the Agents page. | The dashboard can enrol and configure a fake agent, and shows classic agents through the same model | L |
| 2 | **Agent core**, Linux `x86_64` first. `core` crate, discovery to catalogue, configuration, scheduler, buffer, transport, service unit. Basic collectors (CPU, memory, disks, network totals, `hwmon`). Installed by hand until phase 6. | A real agent that enrols, waits, is configured and runs on the ProLiant | L |
| 3 | **The ProLiant, from inside.** Both CPU packages (`coretemp`), the iLO's sensors through in-band IPMI (temperatures, fans, power supplies, power draw), the Smart Array controller and its drives (`ssacli`, SMART), NIC temperatures, the Intel GPU, RAPL energy. Needs root for the IPMI device, so the service unit grants exactly that. | The ProLiant's hardware health in the dashboard | M |
| 4 | **Synology.** The poller (`wyrmwatch-snmpagent`, built on the same `core`) reads the NAS over SNMP with the Synology MIB (the NAS needs only SNMP switched on), then an agent on the NAS as a static binary for what SNMP does not give. Temperatures, fans, power, volumes and RAID, disk health, UPS. | The NAS in the dashboard | M |
| 5 | **Network detail.** Per-interface counters, errors, link state, latency and loss, connections; the Network page uses them. | The page the roadmap asks for | M |
| 6 | **Release pipeline.** Cross-compiled builds from CI, signed by hand with the release key, installers, update flow with verification and rollback. | One command installs or updates the agent; agents refuse anything unsigned | M |
| 7 | **Raspberry Pi.** The `aarch64` and `armv7` builds, Pi-specific sensors (throttling, voltage). | A Pi that reports like any other node | S |
| 8 | **Parity and PCs.** Windows service and generic Linux PCs; Docker, GPU, Tailscale (local socket, not the command), power, pending updates, VPN leak checks, systemd units, so the new agent can do everything the classic one does. | Run both on one machine and compare | L |
| 9 | **The rest**, as wanted: IPMI and Redfish over the network, UPSes (NUT, apcupsd, SNMP cards), ZFS, mdadm and other RAID, accelerators. | Each source with fixtures and tests | L |

Phases 1 and 5 need no Rust. The server and the Network page can be built against the simulator first, and a
classic agent can be given a few extra network figures sooner if the page is wanted before the new agent.

## 11. Targets

Measured on the default profile, per machine, and checked in CI:

- under 10 MB resident, under 0.5 percent of one core on average;
- an agent that is paused or unconfigured costs almost nothing;
- a 24-hour outage loses no tracked samples, unless the agent restarts;
- adding a source means adding one collector crate and a fixture, with no change to the protocol, the server
  or the pages.

Measured on the ProLiant on 2026-12-25, with everything sent every 10 seconds: 2.4 MB and about 0.5 percent of
one core. Nothing checks this in CI yet.
