# GoatTheBot

A premium Discord bot that builds and controls VPS machines. The bot is
**GoatTheBot**, it runs with `python3 bot.py`, and the prefix is `<`.

Every VPS is a real virtual machine with **QEMU + KVM** (or a Docker
container when the host has no KVM). Each VPS gets its own **random IPv4
address**, and users enter it **only through an sshx.io link**. There is no
`ssh root@ip` and no port to open.

## Features

- `<create @user` builds a VPS in about a minute
- QEMU + KVM virtual machines, Docker containers as fallback
- One random IPv4 address per VPS, from `NET_SUBNET`
- Access only through `https://sshx.io/s/...` links
- Control panel with buttons: start, stop, restart, SSHX
- Expiry date, renewal direct message with a button, auto stop on expiry
- Live status in the bot presence: running and stopped VM counts
- `<bio` panel with running / stopped / suspended / expired and more
- Node information: CPU, RAM, disk, load, KVM, Docker
- Bot admins, action log channel, premium embeds with standard emojis
- `auto.sh` installs everything and starts the bot with `python3 bot.py`
- **No systemd.** Use `bash start.sh` and `bash stop.sh`

## Quick start

```bash
unzip novavps.zip && cd novavps
bash auto.sh
```

`auto.sh` does these steps:

1. Installs `python3`, `pip`, `venv`, QEMU/KVM tools and Docker
2. Checks `/dev/kvm` and warns when KVM is missing
3. Creates `.venv` and installs `requirements.txt`
4. Asks for the token, owner ID, backend, IPv4 network and default plan
5. Writes `.env` (mode 600)
6. Stops an old bot process and runs `.venv/bin/python bot.py` in the
   background with a PID file

After that, turn on the two privileged intents in the Discord developer
portal (Bot tab): **MESSAGE CONTENT INTENT** and **SERVER MEMBERS INTENT**.
Prefix commands do not work without the message content intent.

Start and stop later:

```bash
bash start.sh     # background start, logs/bot.log
bash stop.sh      # stop
.venv/bin/python bot.py   # run in the foreground
```

## Commands

| Command | Who | What it does |
| --- | --- | --- |
| `<help` | all | Command menu, or `<help <command>` |
| `<vpslist` | all | List your VPS with IPv4 and status |
| `<manage` | all | Panel: start, stop, restart, SSHX |
| `<sshx` | all | Open an sshx.io terminal link |
| `<bio` | all | Live panel: running, stopped, owners, backend |
| `<create @user [ram] [cores] [disk]` | admin | Build a VPS (MB / vCPU / GB) |
| `<delete @user` | admin | Delete a VPS (with confirmation) |
| `<renew dm @user` | admin | Send a renewal DM with a button |
| `<extend @user [days]` | admin | Add days without the DM |
| `<reinstall @user` | admin | Clean rebuild on a fresh disk |
| `<suspend @user` / `<resume @user` | admin | Lock or unlock a VPS |
| `<resetpw @user` | admin | New root console password |
| `<info @user` | admin | Full VPS details |
| `<refresh` | admin | Read the real machine state |
| `<nodeinfo` | admin | All specs of this node |
| `<admin add/remove/list` | admin | Manage bot admins |
| `<stats`, `<ping`, `<uptime`, `<support` | all | Bot information |
| `<invite` | owner | Bot invite link |

Aliases: `<list`, `<myvps`, `<servers`, `<panel`, `<control`, `<ssh`,
`<deploy`, `<new`, `<destroy`, `<rebuild`, `<lock`, `<unlock`, `<password`,
`<botinfo`, `<about`, `<fleet`.

## How a VPS works

### QEMU + KVM (default when `/dev/kvm` exists)

1. The bot allocates one random IPv4 address from `NET_SUBNET`
2. It builds a qcow2 disk from a Debian cloud image
3. Cloud-init sets the hostname, the root password and the bot SSH key
4. QEMU boots the VM with `-enable-kvm -smp N -m RAM`
5. The VM gets the address through QEMU user networking
6. The bot logs in with its own key and starts `sshx` inside the VM
7. You get `https://sshx.io/s/...` and a full root shell in the browser

### Docker (fallback, no KVM needed)

1. Random IPv4 from the same pool, on the `goatthebot-net` network
2. One container per VPS with RAM, CPU and disk limits
3. The bot starts `sshx` inside the container
4. You get the same sshx.io link

`VPS_BACKEND=auto` picks QEMU when KVM is ready and Docker when it is not.
Set `VPS_BACKEND=qemu` to require KVM, or `VPS_BACKEND=docker` to force
Docker.

## Access: sshx only

`<sshx` runs the sshx client inside the machine and returns a private,
encrypted link:

```
https://sshx.io/s/AbC123XyZ#key
```

Open it in any browser to get the terminal. The link dies when the VPS
stops or when you ask for a new one. Keep it private: the link is the key.

## Deploy options

### 1. Installer (recommended)

```bash
bash auto.sh
```

### 2. Start by hand (no systemd)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # then edit TOKEN, OWNER_ID
.venv/bin/python bot.py
```

### 3. Docker Compose

```bash
cp .env.example .env       # edit TOKEN, OWNER_ID
docker compose up -d --build
docker compose logs -f
```

The bot needs `/var/run/docker.sock` for the Docker backend and
`/dev/kvm` for the QEMU backend. `docker-compose.yml` already passes both.

## Settings that matter

| Setting | Default | Meaning |
| --- | --- | --- |
| `TOKEN` | empty | Discord bot token |
| `OWNER_ID` | empty | Your Discord user ID |
| `BOT_NAME` | `GoatTheBot` | Name in embeds |
| `PREFIX` | `<` | Command prefix |
| `VPS_BACKEND` | `auto` | `auto`, `qemu` or `docker` |
| `NET_SUBNET` | `10.66.0.0/24` | Pool for the random IPv4 |
| `MAX_VPS_PER_USER` | `1` | VPS limit per user |
| `VPS_TTL_DAYS` | `30` | Life of a new VPS |
| `RENEW_DAYS` | `30` | Days added by a renewal |
| `SSHX_WAIT_SECONDS` | `25` | Time to wait for the sshx link |

## Files

```
auto.sh            installer: python3, QEMU/KVM, Docker, .env, start
start.sh           background start with python3 bot.py
stop.sh            stop the background bot
bot.py             entry point, presence with live counts, expiry watcher
config.py          reads .env / environment
database.py        SQLite: VPS records, bot admins
node.py            processes, free ports, random IPv4, sshx script
vps_manager.py     picks the backend, creates and controls VPS
qemu_backend.py    QEMU + KVM virtual machines
docker_backend.py  Docker containers
utils.py           embeds, checks, formatting
cogs/core.py       help, ping, bio, stats, uptime, nodeinfo, invite
cogs/vps.py        create, vpslist, manage, sshx, delete, renew, ...
cogs/admin.py      admin add / remove / list
Dockerfile         bot image
docker-compose.yml Docker deploy
.env.example       all settings with defaults
```

## Troubleshooting

**`<create` says KVM is not ready.** The host has no `/dev/kvm`. Set
`VPS_BACKEND=docker` in `.env` and restart the bot, or choose a host that
offers nested virtualisation.

**`/dev/kvm: permission denied`.** Run the bot as root, or add the user to
group `kvm`: `usermod -aG kvm "$USER"`.

**The VM does not answer.** The first boot installs cloud-init and can take
up to two minutes on a slow disk. Check `data/qemu/vms/<name>.log`.

**`sshx` gives no link.** The machine needs `curl` or `wget` and internet
access. The bot installs sshx on the first call; a stopped VPS cannot open
a session.

**Commands do nothing.** Turn on MESSAGE CONTENT INTENT, then restart the
bot with `bash stop.sh && bash start.sh`.

## Notes

- VM disks live in `data/qemu/vms`. `<delete` and `<reinstall` remove them.
- The first QEMU create downloads a ~350 MB cloud image once.
- Keep `.env` private. It holds the bot token.
- The bot uses standard Discord emojis, so embeds look the same on every
  server.
