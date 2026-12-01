# Miracle VM1 (GTX-V1)

A Discord bot that deploys and runs **real Debian 13 virtual machines** on a
KVM-enabled Docker host. Every VM has its own kernel, its own disk, root SSH
access and a full graphical console you can open in a browser.

Runs on any Docker host, including **Alpine Linux** — no systemd, no
`systemctl`, and the bot never needs the Docker CLI.

---

## How a VM is deployed

Every machine is the same image, started exactly like the official recipe:

```sh
docker run -d --name gtx-alice-1234 --restart unless-stopped \
  --device /dev/kvm \
  -p <ssh>:2222 -p <vnc>:6080 -p <web>:8006 \
  -v gtx-alice-1234-vm:/vm \
  -e RAM=8192 -e CPU=4 -e DISK=64 \
  -e ROOT_PASS=... -e VNC_PASS=... \
  -e BRAND_NAME="Debian" -e BRAND_VERSION="13" \
  hopingboyz/debian13vm
```

The bot allocates the three host ports (SSH, VNC console, web panel) for each
VM, generates both passwords, caps the container to the RAM and CPU that were
sold, and keeps the whole machine on one named volume so `>delete` really
deletes it.

**Requirements on the host:** a kernel with KVM, `/dev/kvm` present, and the
Docker daemon allowed to use it. `ls -l /dev/kvm` on the host must exist; on a
VPS host you also need nested virtualisation enabled.

---

## Quick start

```sh
cp .env.example .env
# set DISCORD_TOKEN, BOT_OWNER_ID, PUBLIC_HOST
docker compose up -d --build
```

On Alpine:

```sh
apk add docker docker-cli-compose
rc-update add docker default
rc-service docker start
```

Discord Developer Portal → your app → **Bot**:
* enable **Message Content Intent** and **Server Members Intent**
* invite it with `bot` + `applications.commands`

---

## `>create @user` — the deployment wizard

Staff run `>create @user` and the bot posts a live wizard. Nothing is deployed
until **Deploy** is pressed.

1. **Node** — where it runs (skipped when only one node is configured).
2. **Set specs** — one form, in the units people actually type:
   * RAM in GB — `8G`, `64G`, up to **128 GB**
   * Disk in GB — `64G`, up to **500 GB**
   * Cores — up to **16**
3. **Auto-renew** — toggle on/off.
4. **Deploy** — pulls the image on first use, boots the machine, DMs the
   credentials (SSH + VNC) and watches until it is running.

Only one software is offered: **Debian 13 (KVM)**.

---

## The VNC console

Every VM has its **own VNC port** (and its own VNC password). Two ways in:

* **direct** — `http://<PUBLIC_HOST>:<vnc-port>/vnc.html` (port must be
  reachable from the internet),
* **public link** — press **VNC** in the panel, or run `>vnc`. The bot installs
  `cloudflared` inside the machine and opens a **Cloudflare quick tunnel** to
  its noVNC console, then DMs the owner a link like
  `https://random-words.trycloudflare.com`.

Quick tunnels are temporary and get a new hostname every time, so pressing
**VNC** again simply produces a fresh link. Nothing needs to be installed on
the host — cloudflared lives inside the VM.

---

## Commands

| Command | Who | What it does |
| --- | --- | --- |
| `>create @user` | staff | Deployment wizard: node → specs → deploy |
| `>reinstall @user` | staff | Delete the VM and deploy a fresh one (same plan, new passwords/ports) |
| `>repair [@user]` | staff | Check a VM and rebuild its console tunnel |
| `>delete vps @user` / `>delete vps all` | staff | Remove one VM or everything (disk included) |
| `>renew @user <y\|n>` | staff | Toggle auto-renew and reset the timer |
| `>vpslist` | staff | Every VM with live status |
| `>stats` | staff | Engine status (host hardware is never shown) |
| `>admin add/remove/list` | owner | Manage staff |
| `>manage [@user]` | owner/staff | Control panel |
| `>myvps` | owner | Your VM at a glance |
| `>vnc [@user]` | owner/staff | Public console link by DM |
| `>ssh [@user]` | owner/staff | SSH + VNC credentials by DM |
| `>start` / `>stop` / `>restart` | owner/staff | Power actions |
| `>ping` / `>uptime` / `>help` | everyone | Info |

**Panel buttons:** `VNC` (console link in DM) · `SSH` (credentials in DM) ·
`START` · `STOP` · `RESTART`. Panels are registered at startup, so they keep
working after a restart.

Members only ever see their own plan — RAM, cores, disk, OS, node label, ports.
Host CPU, RAM, kernel and OS are never displayed anywhere.

---

## Limits

| Resource | Range |
| --- | --- |
| RAM | 1 – 128 GB (passed to the VM as `RAM`, the cgroup is capped just above it) |
| CPU | 1 – 16 vCPU (`CPU` + a Docker CPU quota) |
| Disk | 8 – 500 GB (`DISK`, the size of the VM's own disk) |

The machine cannot borrow more RAM than it was sold: the container is capped at
the sold amount plus a fixed 1 GB for QEMU/overlay overhead, with swap capped at
the same value.

---

## Scripts

| Script | Where | Purpose |
| --- | --- | --- |
| `scripts/vnc-tunnel.sh` | inside a VM | installs cloudflared, opens the console tunnel |
| `scripts/fix.sh` | Docker host | list VMs, rebuild console tunnels, read logs, rebuild the bot |
| `scripts/token-fix.sh` | Docker host | fixes `Improper token has been passed` |
| `scripts/update.sh` | Docker host | updates the whole bot: files, image, container |

All of them are plain POSIX `sh`, so they work on Alpine (busybox ash).

```sh
./scripts/fix.sh --list
./scripts/fix.sh --tunnel              # every running VM
./scripts/fix.sh --tunnel gtx-abc-1234
./scripts/fix.sh --logs gtx-abc-1234
```

---

## Updating

One command, on the Docker host, in the bot folder:

```sh
./scripts/update.sh                       # rebuild the image, restart, keep data
./scripts/update.sh --from GTX-V1.zip     # install a newer package, then rebuild
./scripts/update.sh --images              # also pull the Debian 13 VM image
./scripts/update.sh --check               # show what it would do, change nothing
./scripts/update.sh --no-deploy           # copy files only
./scripts/update.sh --no-backup
```

What it does:

1. backs up `.env`, `data/` and the current code to `backups/miracle-<date>.tar.gz`
2. with `--from`, unpacks the package and replaces the code (`bot.py`, `core/`,
   `cogs/`, `scripts/`, `Dockerfile`, `requirements.txt`)
3. keeps your `.env`, `data/` (VM records and passwords) untouched, and never
   overwrites a customised `docker-compose.yml` — the new one lands next to it
   as `docker-compose.yml.new`
4. rebuilds the bot image, recreates the container and waits until it is
   `running`, then prints the last log lines

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `This node cannot run a KVM machine: /dev/kvm is missing` | enable hardware/nested virtualisation; `ls -l /dev/kvm` on the host must exist |
| `Improper token has been passed` / `401 Unauthorized` | run `./scripts/token-fix.sh` |
| `Cannot reach the Docker daemon` at startup | `/var/run/docker.sock` not mounted, or no permission |
| `Could not pull hopingboyz/debian13vm` | the host needs internet access to Docker Hub; try `docker pull hopingboyz/debian13vm` |
| VNC page does not load on the direct port | that port is not open in the host firewall — use the **VNC** button instead (Cloudflare tunnel) |
| `cloudflared did not publish a link` | the VM has no internet, or GitHub is blocked; retry with `>repair @user` |
| Tunnel link stopped working | quick tunnels expire — press **VNC** again |
| Buttons say "interaction failed" | the bot restarted before the panel was registered — run `>manage` once |
| User gets no DMs | they must allow DMs from server members |

---

## Project layout

```
GTX-V1/
├── bot.py                    # entrypoint, intents, error handling, panel restore
├── core/
│   ├── config.py             # environment settings, node list, port pools
│   ├── distros.py            # the Debian 13 KVM machine definition
│   ├── docker_manager.py     # docker run flags, ports, cloudflared tunnels
│   ├── provisioning.py       # boot watching + "your VM is ready" DM
│   ├── store.py              # JSON persistence
│   ├── ui.py                 # premium embeds + persistent button views
│   ├── checks.py             # staff check
│   └── utils.py              # size parsing (`8G`, `64G`), formatting
├── cogs/
│   ├── vps.py                # create wizard, reinstall, manage, ssh, vnc, power
│   ├── admin.py              # admin, delete, renew, vpslist, stats
│   ├── general.py            # help, ping, uptime
│   └── tasks.py              # renewals, expiry
├── scripts/
│   ├── vnc-tunnel.sh
│   ├── fix.sh
│   ├── token-fix.sh
│   └── update.sh
├── VERSION
├── Dockerfile
├── docker-compose.yml
└── .env.example
```

Secrets live in `.env` and `data/data.json` (root + VNC passwords). Both are
git-ignored — never share them.
