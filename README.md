# Miracle VM1

Discord front end for KVM virtual machines built from QEMU-in-Docker images.
Every machine is one container, so `free -h`, `df -h` and `neofetch` inside it
report **that machine's** RAM, disk and CPU - never the host's.

Access is an **sshx browser terminal**, started inside the guest. There is no
SSH command, no published SSH-only workflow and no VNC port anywhere.

```
Default machine    6 GB RAM · 4 vCPU · 150 GB disk
Resize             >spec 8 6 200      (disk kept)
Machines           unlimited per member (MAX_VPS_PER_USER=0)
Operating systems  Debian 13 · Debian 12 · Ubuntu 22.04 · Ubuntu 24.04
Terminals          unlimited per machine, each one independent
Guards             exit detector (freeze instead of shutdown) + QEMU guard
```

## Install

```sh
unzip GTX-V1.zip
cd GTX-V1
sudo ./scripts/install.sh
```

The installer asks for the settings (token, owner ID, public IP, spec, nodes),
installs Docker and Python, builds the virtualenv, registers the `miracle`
systemd service, starts the bot and shows its logs.

Useful flags: `--keep-env` (reuse `.env`), `--no-service` (no systemd unit),
`--help`.

## Without the installer

```sh
sh scripts/setup-env.sh                     # asks for every .env value
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
nohup .venv/bin/python bot.py > miracle.log 2>&1 &
tail -f miracle.log
```

Requirements: Docker with `/dev/kvm`, Python 3.10+.

## Commands

Members:

| Command | What it does |
| --- | --- |
| `vps` | every machine you own (there is no limit) |
| `manage [@user\|name]` | control panel with buttons and live stats |
| `myvps` / `info [@user\|name]` | pick a machine / full details |
| `spec [ram] [core] [disk]` | resize it - the disk is kept |
| `password` | your root password, sent by DM only |
| `sshx [@user\|name]` | open a **new** browser terminal (unlimited) |
| `sessions [@user\|name]` | every terminal currently open |
| `endsession <id>` / `endall` | close one / all of them |
| `usage [@user\|name]` | live CPU, RAM, disk, load |
| `suspend` / `resume` | freeze with `docker pause` / continue |
| `restart` / `repair` | reboot / bring back and reinstall sshx (animated) |

When you own several machines, commands without a name show a menu instead of
guessing which one you meant.

Staff:

| Command | What it does |
| --- | --- |
| `staff help` | the full staff page |
| `create @user [ram] [cpu] [disk]` | deploy (pick the OS **and the node**) |
| `spec @user [ram] [cpu] [disk]` | resize someone's machine |
| `reinstall @user` | wipe and rebuild with a new password |
| `delete vps @user\|name\|all` | delete machines (asks to confirm) |
| `stop [@user]` | power off, disk kept |
| `vpslist` / `nodes` / `stats` / `images` | fleet, nodes, engine, images |
| `renew @user <y\|n>` | auto-renew on/off |
| `staff qemu [@user]` | scan for QEMU now and freeze on a hit |
| `staff add/remove/list` | staff access (owner only) |

Panel buttons: **NEW TERMINAL · STATS · SESSIONS · SUSPEND/RESUME · RESTART · REFRESH**.
A suspended machine disables terminal and statistics buttons and says
`VPS SUSPENDED` - the panel never offers a shell it cannot deliver.

## Terminals

`sshx` never kills the previous session. Each run starts its own process with
its own log inside the guest and stores the link with the session id, so a
machine can hold as many terminals as you open. `SSHX_MAX_SESSIONS=0` (default)
means no limit; set a number to keep only the newest N.

sshx is installed inside the guest after every boot: the installer retries the
package manager, then the official script, then downloads the release binary
straight from GitHub. If a boot was too early for the network, a background
retry installs it later, and opening a terminal installs it on the spot before
starting the session.

## Guards

**Exit detector** - Docker restarts an `unless-stopped` container after an
in-guest shutdown, which bumps `RestartCount`. A jump in that counter, a
crash, or a container stopped outside the panel is treated as an exit: the
machine is paused and marked suspended, its owner is DM'd and the alert
channel is told.

**QEMU guard** - every `QEMU_INTERVAL` seconds each running machine is checked
for `qemu-system-*` binaries, the `qemu-system` / `qemu-utils` packages and
running QEMU processes. A hit freezes the machine immediately (`docker pause`)
and staff can inspect it. Only QEMU is watched.

The guard never looks during a deployment: a machine is built by QEMU inside
its own container, so checking it while it boots would flag the hypervisor that
is creating it. Every boot, resize and resume starts a quiet window of
`QEMU_GRACE` seconds (120 by default); only after that does the guard look
inside the guest.

## Nodes

A node is a Docker endpoint. `main` is the local socket; add more for extra
hosts and pick one in the create wizard:

```
NODES=main,edge
NODE_EDGE_DOCKER_HOST=ssh://root@10.0.0.5
NODE_EDGE_CONNECT_HOST=10.0.0.5
NODE_EDGE_LABEL=Edge 1
```

## Images

Each OS has an ordered list of candidate tags. If a tag has moved, the bot
pulls and boots the next candidate and records which one worked. Override the
first candidate with `IMAGE_DEBIAN13=...`, `IMAGE_DEBIAN12=...`,
`IMAGE_UBUNTU2204=...`, `IMAGE_UBUNTU2404=...`.

Both `2222` and `22` are published for every machine, and the bot keeps
whichever port sshd really answers on.

## Files

```
bot.py                  the bot, its error handling and startup checks
core/config.py          every setting, read from .env (nodes, spec, guards)
core/distros.py         the four OSes and their candidate images
core/emoji.py           the only emoji the bot is allowed to use
core/docker_manager.py  containers, nodes, ports, guest SSH, sessions, stats
core/provisioning.py    boot wait, image fallback, hostname, sshx install
core/store.py           JSON records (disk 600) for machines, sessions, staff
core/ui.py              embeds, the panel, the deployment animation
cogs/vps.py             create wizard, deploy, terminals, stats, power
cogs/tasks.py           exit detector, QEMU guard, renewals
cogs/admin.py           staff help, nodes, delete, renew, fleet, images
cogs/general.py         help, ping, uptime
scripts/install.sh      interactive installer + systemd service
scripts/setup-env.sh    asks for every .env value and writes it
scripts/fix.sh          diagnostics (also --pause / --unpause / --stats)
scripts/update.sh       dependency refresh + restart
scripts/token-fix.sh    token rotation
```

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `/dev/kvm is missing` | enable virtualisation (or nested KVM) on the host |
| `No image for this OS would boot` | try another OS, or set `IMAGE_<OS>` to a working tag |
| `Deployment failed` | `./scripts/fix.sh --logs <container>` |
| Terminal button disabled | the machine is suspended or not running - press RESUME |
| `sshx did not publish a link` | guest cannot reach sshx.io / github.com - `repair` shows the installer log |
| Machine keeps suspending | `vpslist` shows the reason; check for QEMU inside the guest |
| `SSH refused the root password` | `reinstall @user` (rebuilds with a new random password) |
