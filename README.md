# GTX-V1 — Miracle VM1

A Discord bot that deploys and controls VM-style VPS containers on a Docker host.
It is built for a container-only environment: **no systemd, no systemctl, no SSH
into the host** — everything happens through the Docker socket, and Docker's
`restart: unless-stopped` policy keeps the bot alive.

Bot name: **Miracle VM1** · Default prefix: `>` · Runtime: Python 3.12 + discord.py
· Packaged in `files/GTX-V1`.

## What it does

- Deploys one VPS per member from your image with random root/VNC passwords,
  random free host ports and a dedicated data volume.
- `>manage` opens an embed with **SSHX / SSH / START / STOP / RESTART** buttons.
- `>sshx` starts [sshx](https://sshx.io) inside the VPS and sends the browser
  terminal link **to the owner's DM** (never to a channel).
- `>ssh` sends the SSH command, root password and noVNC/web console details by DM.
- Tracks auto-renew / expiry and warns the owner before a VPS expires.

## Commands

| Command | Who | What it does |
| --- | --- | --- |
| `>create @user <RAM> <cores> <disk> <y\|n>` | staff | Deploy a VPS. `y` = auto-renew, `n` = expires after `VPS_TTL_DAYS` |
| `>manage [@user]` | owner / staff | Button panel: SSHX, SSH, START, STOP, RESTART |
| `>sshx [@user]` | owner / staff | Start sshx and DM the link |
| `>ssh [@user]` | owner / staff | DM the SSH + console credentials |
| `>start [@user]` / `>stop [@user]` / `>restart [@user]` | owner / staff | Power actions |
| `>myvps` | owner | Quick status panel for your own VPS |
| `>delete vps @user` / `>delete vps all` | staff | Delete one VPS or all of them (confirmation buttons) |
| `>renew @user <y\|n>` | staff | Toggle auto-renew and reset the expiry date |
| `>vpslist` | staff | Every deployed VPS with status |
| `>stats` | staff | Docker host + bot statistics |
| `>admin add @user` / `>admin remove @user` / `>admin list` | owner only | Manage the staff list |
| `>uptime`, `>ping`, `>help` | everyone | Basics |

Users can only ever act on their own VPS (or staff on anyone's).

## Setup

### 1. Create the Discord application

1. Open <https://discord.com/developers/applications> → **New Application**.
2. **Bot** tab → **Reset Token** → copy the token.
3. Still on **Bot**, enable **Message Content Intent** and **Server Members Intent**.
4. **OAuth2 → URL Generator**: scopes `bot`, permissions `Send Messages`,
   `Embed Links`, `Read Message History`. Invite the bot with that URL.
5. Enable Discord's developer mode and copy your own user ID (that is `BOT_OWNER_ID`).

### 2. Configure

```bash
cd GTX-V1
cp .env.example .env
# edit .env: DISCORD_TOKEN, BOT_OWNER_ID, PUBLIC_HOST
```

`PUBLIC_HOST` is the address users connect to (the host's public IP or DNS name).
Ports `20000+`, `30000+` and `40000+` must be reachable from the internet.

### 3. Run it

```bash
docker compose up -d --build
docker compose logs -f
```

That is the whole install. The bot container has no systemd inside; it runs
`python -u bot.py` as PID 1 under `tini` and restarts itself if it crashes.

### 4. Host requirements

- Docker Engine on Linux, with the socket reachable at `/var/run/docker.sock`.
- KVM for VM-style images: `ls -l /dev/kvm` must exist and the host CPU must
  expose virtualisation (`kvm-ok` / `egrep -c '(vmx|svm)' /proc/cpuinfo`).
  If your image does not need KVM, set `REQUIRE_KVM=false`.
- Enough disk for the image + one volume per VPS.

## How deployment maps to Docker

Each `>create` produces the equivalent of:

```bash
docker run -d \
  --name gtx-hopey-1234 \
  --restart unless-stopped \
  --device /dev/kvm \
  -p <ssh_port>:2222 -p <novnc_port>:6080 -p <web_port>:8006 \
  -v gtx-hopey-1234-data:/vm \
  -e RAM=8192 -e CPU=4 -e DISK=64 \
  -e ROOT_PASS=<random 20 chars> \
  -e VNC_PASS=<random 8 chars> \
  -e BRAND_NAME="Debian" -e BRAND_VERSION="13" \
  hopingboyz/debian13vm
```

Ports, passwords and the name are generated per VPS; the name uses the member's
display name plus the last digits of their ID, so it stays readable and unique.

## Data and secrets

- `data/data.json` holds VPS records (including root/VNC passwords), the admin
  list and expiry timestamps. It is mounted from the host and git-ignored.
- The Docker socket is effectively root on the host. Run this bot only on a
  machine you control and keep the token and `.env` private.
- sshx links and passwords are delivered by DM only. If a user has DMs closed
  the bot refuses to post them in a channel and tells the user what to change.

## Renewal behaviour

- `y` (auto-renew on): the background task extends the expiry date whenever it
  gets close, so the VPS stays up.
- `n` (auto-renew off): the VPS expires after `VPS_TTL_DAYS`. The owner gets a DM
  three days before, then at expiry the container is stopped (the disk is kept).
  Staff can bring it back with `>renew @user y` followed by `>start @user`.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `Cannot reach the Docker daemon` at startup | `/var/run/docker.sock` not mounted, or the process lacks permission |
| `KVM is not available on this host` | enable nested virtualisation, expose `/dev/kvm`, or set `REQUIRE_KVM=false` |
| Image pull fails | Log in to the registry or pre-pull the image on the host |
| `sshx did not publish a link` | the VPS needs internet + `curl` or `wget`; check the message the bot shows |
| Buttons say "This interaction failed" | the panel expired after 15 minutes or the bot restarted; run `>manage` again |
| User gets no DMs | they must allow DMs from server members |

## Project layout

```
GTX-V1/
├── bot.py                 # entrypoint, intents, error handling
├── core/
│   ├── config.py          # environment settings
│   ├── docker_manager.py  # all Docker calls (async, no CLI)
│   ├── store.py           # JSON persistence
│   ├── ui.py              # embeds + button views
│   ├── checks.py          # staff check
│   └── utils.py
├── cogs/
│   ├── vps.py             # create, manage, ssh, sshx, start/stop/restart
│   ├── admin.py           # admin, delete, renew, vpslist, stats
│   ├── general.py         # help, ping, uptime
│   └── tasks.py           # auto-renew / expiry loop
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── .env.example
```
