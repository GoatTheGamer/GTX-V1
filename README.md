# Miracle VM1

Premium KVM virtual machines controlled from Discord **and** from a browser
control room. Every machine is a real virtual machine booted from an official
Debian / Ubuntu cloud image, so `free -h`, `df -h` and `neofetch` inside it
report **that machine's** RAM, disk and CPU - never the host's.

```
Default machine    8 GB RAM · 4 vCPU · 150 GB disk
Resize             >spec 8 6 200      (disk kept)
Machines           unlimited per member (MAX_VPS_PER_USER=0)
Operating systems  Debian 13 · Debian 12 · Ubuntu 22.04 · Ubuntu 24.04
Terminals          unlimited sshx terminals + a live in-browser console
Panel              multi-page dashboard, live console, power buttons
Guards             exit detector (freeze instead of shutdown)
Branding           premium ASCII banner on every login, terminal and `clear`
```

## Install

```sh
unzip GTX-V1.zip
cd GTX-V1
sudo ./scripts/install.sh
```

The installer asks for the settings (token, owner ID, public IP, spec, panel
password, nodes), installs Docker and Python, builds the virtualenv, registers
the `miracle` systemd service, starts the bot and shows its logs.

Useful flags: `--keep-env` (reuse `.env`), `--no-service` (no systemd unit),
`--skip-images`, `--help`.

The installer also builds the official OS images (the slowest step, a few GB of
download). Rebuild or add them later with:

```sh
sudo ./scripts/build-images.sh
```

It builds `miracle/official-debian13`, `-debian12`, `-ubuntu2204` and
`-ubuntu2404` straight from cloud.debian.org / cloud-images.ubuntu.com.
Without them the bot falls back to the older registry images, so nothing
breaks if you skip this step.

## Without the installer

```sh
sh scripts/setup-env.sh                     # asks for every .env value
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
nohup .venv/bin/python bot.py > miracle.log 2>&1 &
tail -f miracle.log
```

Requirements: Docker with `/dev/kvm`, Python 3.10+.

## The web panel

Once `PANEL_PASSWORD` is set the panel listens on `PANEL_PORT` (8080):

```
http://<your-server-ip>:8080
```

Sign in with **only a username and a password**:

| Username | Password | What you see |
| --- | --- | --- |
| `root` (or the machine name / hostname) | that machine's root password | that machine: dashboard, details, console |
| `PANEL_USERNAME` (default `admin`) | `PANEL_PASSWORD` | the whole fleet |

Pages: **Dashboard** (live CPU/RAM/disk per machine), **Machines** (list and
per-machine power controls), **Console** (a real xterm.js terminal wired to an
SSH shell inside the guest) and **Help**. Sessions last 12 hours and are held
in an HttpOnly cookie; passwords never appear in a URL or a log.

`>panel` in Discord DMs the panel address and the username to use.

## Commands

Members:

| Command | What it does |
| --- | --- |
| `vps` | every machine you own (there is no limit) |
| `manage [@user\|name]` | Discord control panel with buttons and live stats |
| `panel [@user\|name]` | the web panel address, by DM |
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
| `logs [@user\|name]` / `logs all` | one machine's output / the main log + fleet |
| `doctor` | self-check: Docker, KVM, images, panel, nodes |
| `renew @user <y\|n>` | auto-renew on/off |
| `default hostname <name>` | hostname every new machine gets (`reset` to clear) |
| `default` | show the current defaults |
| `staff add/remove/list` | staff access (owner only) |

`>default hostname vps-node` renames the machines that already exist too, so
the default machine really changes - prompt, banner and all.

Panel buttons: **NEW TERMINAL · STATS · SESSIONS · SUSPEND/RESUME · RESTART · REFRESH**.
A suspended machine disables terminal and statistics buttons and says
`VPS SUSPENDED` - the panel never offers a shell it cannot deliver.

## Terminals and the banner

`sshx` never kills the previous session. Each run starts its own process with
its own log inside the guest and stores the link with the session id, so a
machine can hold as many terminals as you open. `SSHX_MAX_SESSIONS=0` (default)
means no limit; set a number to keep only the newest N. Each session runs in its
own process group, so closing one never touches the others.

`>logs all` shows the bot's own log (`data/miracle.log`) plus a line per
machine; `>doctor` lists anything that would stop a deployment from booting.

sshx is installed inside the guest after every boot: the installer retries the
package manager, then the official script, then downloads the release binary
straight from GitHub. If a boot was too early for the network, a background
retry installs it later, and opening a terminal installs it on the spot before
starting the session.

Every machine also gets the Miracle banner (`/etc/profile.d`, the shell rc files
and a `clear` wrapper), so logging in, opening a new terminal or typing `clear`
paints the ASCII logo with the machine's hostname, OS, spec and uptime.

## Guards

**Exit detector** - Docker restarts an `unless-stopped` container after an
in-guest shutdown, which bumps `RestartCount`. A jump in that counter, a
crash, or a container stopped outside the panel is treated as an exit: the
machine is paused and marked suspended, its owner is DM'd and the alert
channel is told.

There is **no QEMU detection any more** - nothing scans the guest for
hypervisors, so a deployment can never suspend itself.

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

Each OS has an ordered list of candidate tags: the official built image first,
then the older registry tags. If a tag has moved, the bot pulls and boots the
next candidate and records which one worked. Override the first candidate with
`IMAGE_DEBIAN13=...`, `IMAGE_DEBIAN12=...`, `IMAGE_UBUNTU2204=...`,
`IMAGE_UBUNTU2404=...`.

Both `2222` and `22` are published for every machine, and the bot keeps
whichever port sshd really answers on.

## Files

```
bot.py                  the bot, its error handling and startup checks
core/config.py          every setting, read from .env (nodes, spec, panel)
core/distros.py         the four OSes and their candidate images
core/emoji.py           the only emoji the bot is allowed to use
core/docker_manager.py  containers, nodes, ports, guest SSH, sessions, banner
core/provisioning.py    boot wait, image fallback, hostname, sshx install
core/store.py           JSON records (disk 600) for machines, sessions, staff
core/ui.py              embeds, the panel, the deployment animation
core/webpanel.py        the browser dashboard, console and login
cogs/vps.py             create wizard, deploy, terminals, stats, power
cogs/tasks.py           exit detector, sshx retry, renewals
cogs/admin.py           staff help, nodes, delete, renew, fleet, defaults
cogs/general.py         help, ping, uptime
docker/Dockerfile       official image build (cloud image + QEMU + cloud-init)
docker/entrypoint.sh    first-boot disk, cloud-init seed, QEMU launch
scripts/install.sh      interactive installer + systemd service
scripts/build-images.sh builds the official OS images
scripts/setup-env.sh    asks for every .env value and writes it
scripts/fix.sh          diagnostics (also --pause / --unpause / --stats)
scripts/update.sh       dependency refresh + restart
scripts/token-fix.sh    token rotation
```

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `/dev/kvm is missing` | enable virtualisation (or nested KVM) on the host |
| `No image for this OS would boot` | run `./scripts/build-images.sh`, try another OS, or set `IMAGE_<OS>` |
| `Deployment failed` | `./scripts/fix.sh --logs <container>` |
| Terminal button disabled | the machine is suspended or not running - press RESUME |
| `sshx did not publish a link` | guest cannot reach sshx.io / github.com - `repair` shows the installer log |
| Panel says "panel is off" | set `PANEL_PASSWORD` in `.env` and restart the bot |
| Panel login rejected | username is `root` / the machine name, password is that machine's root password |
| `SSH refused the root password` | `reinstall @user` (rebuilds with a new random password) |
