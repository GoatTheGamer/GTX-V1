# GoathTheBot

Premium KVM virtual machines controlled from Discord. Every machine is a real
virtual machine booted from an official
Debian / Ubuntu cloud image, so `free -h`, `df -h` and `neofetch` inside it
report **that machine's** RAM, disk and CPU - never the host's.

```
Default machine    8 GB RAM · 4 vCPU · 150 GB disk
Resize             >spec 8 6 200      (disk kept)
Machines           unlimited per member (MAX_VPS_PER_USER=0)
Operating systems  Debian 13 · Debian 12 · Ubuntu 22.04 · Ubuntu 24.04
Terminals          unlimited sshx terminals (start / stop / restart)
Access             sshx only - no web panel, no SSH
Guards             exit detector (restart instead of shutdown)
Branding           premium ASCII banner on every login, terminal and `clear`
```

## Install - one command

```sh
unzip GoathTheBot.zip
cd GoathTheBot
sudo ./auto.sh
```

`auto.sh` installs Python, Docker and the KVM module, builds the virtual
environment, installs every requirement, builds the OS images, writes `.env`
and starts the bot. It asks for the bot token and your user ID once, and reuses
`.env` on later runs.

```sh
sudo ./auto.sh --token XXX --owner 123 --host 1.2.3.4   # no questions at all
sudo ./auto.sh --skip-images                            # skip the image build
sudo ./auto.sh --no-start                               # install only
```

## Install - guided

```sh
sudo ./scripts/install.sh
```

The installer asks for the settings (token, owner ID, public IP, spec, branding,
nodes), installs Docker and Python, builds the virtualenv, registers the
`goath` systemd service, starts the bot and shows its logs.

Useful flags: `--keep-env` (reuse `.env`), `--no-service` (no systemd unit),
`--skip-images`, `--help`.

In a hurry? `scripts/reqs.sh` does the same dependency sweep and starts the
bot, without the long guided questions:

```sh
sudo ./scripts/reqs.sh
```

Flags: `--skip-images`, `--no-start`, `--keep-env`.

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
nohup .venv/bin/python bot.py > goath.log 2>&1 &
tail -f goath.log
```

Requirements: Docker with `/dev/kvm`, Python 3.10+.

## Access

There is exactly one way into a machine: an **sshx browser terminal** started
inside the guest. There is no web panel and no SSH access. The guest sshd is
bound to `127.0.0.1` on the host, so only the bot can use it - the internet
cannot reach it.

```
>sshx start     open another terminal (the open ones keep running)
>sshx stop      close every terminal
>sshx restart   close them all and open one fresh
```

Every terminal link is sent by DM, never posted in a channel.

## Help

`>help` opens a menu: a dropdown with **Overview**, **Your machines**,
**Terminals**, **Staff** and **Protection**. Pick a page and the embed changes;
press **Close** to remove the menu. Nobody else can use a menu you opened.

## Commands

Members:

| Command | What it does |
| --- | --- |
| `vps` | every machine you own (there is no limit) |
| `manage [@user\|name]` | Discord control panel (sshx start / stop / restart) |
| `myvps` / `info [@user\|name]` | pick a machine / full details |
| `spec [ram] [core] [disk]` | resize it - the disk is kept |
| `sshx start [@user\|name]` | open a **new** browser terminal (unlimited) |
| `sshx stop [@user\|name]` | close every terminal |
| `sshx restart [@user\|name]` | close them and open one fresh |
| `sessions [@user\|name]` | every terminal currently open |
| `endsession <id>` / `endall` | close one / all of them |
| `usage [@user\|name]` | live CPU, RAM, disk, load |
| `start` / `stop` | boot a stopped machine / power it off |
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
| `doctor` | self-check: Docker, KVM, images, nodes |
| `renew @user <y\|n>` | auto-renew on/off |
| `default hostname <name>` | hostname every new machine gets (`reset` to clear) |
| `default` | show the current defaults |
| `staff add/remove/list` | staff access (owner only) |

`>default hostname vps-node` renames the machines that already exist too, so
the default machine really changes - prompt, banner and all.

Panel buttons: **SSHX START · SSHX STOP · SSHX RESTART · STATS · REFRESH**.
A machine that is not running disables the terminal buttons - the panel never
offers a shell it cannot deliver.

## Branding

Everything the bot shows comes from `.env`:

```
BOT_NAME=GoathTheBot
BRAND_COLOR=8B5CF6          # accent colour, hex, no #
FOOTER_TEXT=premium machines · Docker + KVM
PREFIX=>
```

Change them, then `systemctl restart goath`. Every embed, button, help page
and the login banner follow the same values.

## Terminals and the banner

`sshx` never kills the previous session. Each run starts its own process with
its own log inside the guest and stores the link with the session id, so a
machine can hold as many terminals as you open. `SSHX_MAX_SESSIONS=0` (default)
means no limit; set a number to keep only the newest N. Each session runs in its
own process group, so closing one never touches the others.

`>logs all` shows the bot's own log (`data/goath.log`) plus a line per
machine; `>doctor` lists anything that would stop a deployment from booting.

sshx is installed inside the guest after every boot: the installer retries the
package manager, then the official script, then downloads the release binary
straight from GitHub. If a boot was too early for the network, a background
retry installs it later, and opening a terminal installs it on the spot before
starting the session.

Every machine also gets the Goath banner (`/etc/profile.d`, the shell rc files
and a `clear` wrapper), so logging in, opening a new terminal or typing `clear`
paints the ASCII logo with the machine's hostname, OS, spec and uptime.

## Guards

**Exit detector** - Docker restarts an `unless-stopped` container after an
in-guest shutdown, which bumps `RestartCount`. A jump in that counter, a crash
or a container stopped from outside is treated as an exit: the machine is
started again on the same disk, its owner is DM'd and the alert channel is
told. Set `AUTO_RECOVER=false` to only report it.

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

The guest sshd ports (`2222` and `22`) are published on `127.0.0.1` only, and
the bot keeps whichever port sshd really answers on. They are never open to
the internet.

## Files

```
bot.py                  the bot, its error handling and startup checks
core/config.py          every setting, read from .env (nodes, spec, branding)
core/distros.py         the four OSes and their candidate images
core/emoji.py           the only emoji the bot is allowed to use
core/docker_manager.py  containers, nodes, ports, guest SSH, sessions, banner
core/provisioning.py    boot wait, image fallback, hostname, sshx install
core/store.py           JSON records (disk 600) for machines, sessions, staff
core/ui.py              embeds, the control panel, the deployment animation
cogs/vps.py             create wizard, deploy, terminals, stats, power
cogs/tasks.py           exit detector, sshx retry, renewals
cogs/admin.py           staff help, nodes, delete, renew, fleet, defaults
cogs/general.py         help, ping, uptime
docker/Dockerfile       official image build (cloud image + QEMU + cloud-init)
docker/entrypoint.sh    first-boot disk, cloud-init seed, QEMU launch
auto.sh                 one command: install everything, then start the bot
scripts/install.sh      interactive installer + systemd service
scripts/reqs.sh         requirements only, then start the bot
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
| SSHX buttons disabled | the machine is not running - run `start` first |
| `sshx did not publish a link` | guest cannot reach sshx.io / github.com - `repair` shows the installer log |
| `The machine is up but SSH has not answered` | wait a minute, then `repair` - the guest is still booting |
