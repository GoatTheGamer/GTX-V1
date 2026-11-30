# GTX-V1 — Miracle VM1

A Discord bot that deploys and controls VM-style VPS containers on a Docker host.
It is built for a container-only environment: **no systemd, no systemctl, no SSH
into the host** — everything happens through the Docker socket, and Docker's
`restart: unless-stopped` policy keeps the bot alive.

Bot name: **Miracle VM1** · Default prefix: `>` · Runtime: Python 3.12 + discord.py

## What it does

- Deploys one VPS per member from your image with random root/VNC passwords,
  fresh free host ports and a dedicated data volume.
- `>manage` opens a premium embed with **SSHX / SSH / TMATE / START / STOP /
  RESTART** buttons. Panels survive bot restarts (persistent custom ids).
- Right after every deployment it installs **sshx** and **tmate** inside the new
  VPS in the background and DMs the owner a working browser-terminal link.
- `>reinstall @user` wipes a VPS and hands the same member a brand new one.
- Tracks auto-renew / expiry and warns the owner before a VPS expires.

## Commands

| Command | Who | What it does |
| --- | --- | --- |
| `>create @user <RAM> <cores> <disk> <y\|n>` | staff | Deploy a VPS. `y` = auto-renew, `n` = expires after `VPS_TTL_DAYS` |
| `>reinstall @user` | staff | Delete the VPS **with its data** and rebuild it (new passwords, new ports) |
| `>manage [@user]` | owner / staff | Button panel: SSHX, SSH, TMATE, START, STOP, RESTART |
| `>sshx [@user]` | owner / staff | Install/start sshx, DM the link |
| `>ssh [@user]` | owner / staff | DM the SSH + noVNC credentials |
| `>tmate [@user]` | owner / staff | Start a tmate session, DM the ssh command |
| `>repair [@user]` | staff | Reinstall sshx + tmate inside a VPS (the "sshx isn't working" fix) |
| `>start` / `>stop` / `>restart` `[@user]` | owner / staff | Power actions |
| `>myvps` | owner | Status panel for your own VPS |
| `>delete vps @user` / `>delete vps all` | staff | Delete one VPS or all of them (confirmation buttons) |
| `>renew @user <y\|n>` | staff | Toggle auto-renew and reset the expiry date |
| `>vpslist` | staff | Every deployed VPS with live status |
| `>stats` | staff | Docker host + bot statistics |
| `>admin add @user` / `>admin remove @user` / `>admin list` | owner only | Manage the staff list |
| `>uptime`, `>ping`, `>help` | everyone | Basics |

Users can only ever act on their own VPS (staff can act on anyone's).

## sshx and tmate

Both tools run **inside the VPS container**, so they never need a public port or
any host configuration — they dial out to their relay.

- **sshx** (`curl -sSf https://sshx.io/get | sh`, then `sshx`) prints a link such
  as `sshx.io/s/bRPTeBxXiY#YKcwyLj03r0tik`. Note there is **no `https://`** in
  what sshx prints — the old parser only looked for full URLs, which is exactly
  why links were "never created". The bot now accepts the bare form and stores
  `https://sshx.io/s/...` for the DM.
- **tmate** (`tmate -S /tmp/tmate.sock new-session -d`, then `tmate ... display -p
  '#{tmate_ssh}'`) gives an `ssh xxxx@nyc1.tmate.io` command that works from any
  terminal, plus a web view.

After `>create` the bot installs the tools automatically (about a minute,
depending on package downloads), starts sshx, saves the link and DMs it to the
owner. The 15-minute maintenance loop retries any VPS that is still missing
tools, so a temporary network hiccup heals itself.

### The shell script that fixes it

`scripts/fix.sh` is the "do it by hand, right now" command. Run it **on the
Docker host**, from the `GTX-V1` folder:

```bash
chmod +x scripts/*.sh
sudo ./scripts/fix.sh              # install sshx + tmate in every VPS
sudo ./scripts/fix.sh --live       # install, then start them and print the links
sudo ./scripts/fix.sh --live gtx-abc-1234   # just one VPS
sudo ./scripts/fix.sh --list       # see which VPS containers exist
sudo ./scripts/fix.sh --rebuild    # also rebuild + restart the bot container
```

It streams `scripts/bootstrap-vps.sh` into each container with
`docker exec -i ... sh -s`, so nothing has to be installed on the host and no
image change is needed. The same script is what the bot itself uses — identical
code, one place to fix bugs.

`scripts/bootstrap-vps.sh` (inside a VPS) supports:

```bash
sh bootstrap-vps.sh install   # install sshx + tmate only
sh bootstrap-vps.sh sshx      # install if needed, start, print the link
sh bootstrap-vps.sh tmate     # install if needed, start, print ssh/web
sh bootstrap-vps.sh all       # both
sh bootstrap-vps.sh status    # what is installed / running
```

It tries the official sshx installer first, then falls back to the static
release tarball from `sshx.s3.amazonaws.com`, installs `curl`/`tar`/`procps`/
`tmate` through apt, apk, dnf, yum, zypper or pacman depending on the image, and
tolerates every step failing — the bot always gets a readable error.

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
  expose virtualisation (`egrep -c '(vmx|svm)' /proc/cpuinfo`). Set
  `REQUIRE_KVM=false` if your image does not need it.
- Enough disk for the image + one volume per VPS.
- Outbound internet inside the VPS containers (sshx and tmate connect outward).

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
`>reinstall` runs exactly the same thing again for a member who already has a
VPS, after removing the old container and volume.

## Data and secrets

- `data/data.json` holds VPS records (including root/VNC passwords), the admin
  list, expiry timestamps and the last sshx/tmate sessions. It is mounted from
  the host and git-ignored.
- The Docker socket is effectively root on the host. Run this bot only on a
  machine you control and keep the token and `.env` private.
- sshx / tmate links and passwords are delivered by DM only. If a user has DMs
  closed the bot refuses to post them in a channel and says what to change.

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
| Image pull fails | log in to the registry or pre-pull the image on the host |
| `sshx did not publish a link` | run `sudo ./scripts/fix.sh --live` on the host, then `>repair @user`; check the VPS has internet |
| sshx link missing for one VPS only | `>repair @user` (reinstalls sshx + tmate), or `./scripts/fix.sh --live <container>` |
| `tmate is not available for this image` | the image has no `tmate` package; sshx still works, use it instead |
| Buttons say "interaction failed" | the bot was restarted before the panel was registered — run `>manage` once; new panels persist |
| `Cannot read the VPS bootstrap script` | rebuild the bot: `docker compose up -d --build` (it ships `scripts/`) |
| User gets no DMs | they must allow DMs from server members |

## Project layout

```
GTX-V1/
├── bot.py                    # entrypoint, intents, error handling, panel restore
├── core/
│   ├── config.py             # environment settings
│   ├── docker_manager.py     # all Docker calls (async, no CLI) + bootstrap runner
│   ├── provisioning.py       # installs tools / starts sshx after a deployment
│   ├── store.py              # JSON persistence
│   ├── ui.py                 # premium embeds + persistent button views
│   ├── checks.py             # staff check
│   └── utils.py
├── cogs/
│   ├── vps.py                # create, reinstall, manage, ssh, sshx, tmate, repair, power
│   ├── admin.py              # admin, delete, renew, vpslist, stats
│   ├── general.py            # help, ping, uptime
│   └── tasks.py              # renewals, expiry, tool maintenance
├── scripts/
│   ├── bootstrap-vps.sh      # runs inside a VPS: installs/starts sshx + tmate
│   └── fix.sh                # runs on the host: one-command repair
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── .env.example
```
