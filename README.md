# GoatTheBot v1

A premium Discord bot that builds and controls VPS machines. The bot is
**GoatTheBot v1**, it runs with `python3 bot.py`, and the prefix is `<`.

Every VPS is a real virtual machine with **QEMU + KVM** (or a Docker
container when the host has no KVM). Each VPS gets its own **random IPv4
address** in the form `78.23.0.<random>`, and users enter it **only through
an sshx.io link**. There is no `ssh root@ip` and no port to open.

## What is new in v1

- Fixed `no such table: vps`: the database is built, checked and repaired
  on every start. A broken file is kept as a backup and built again.
- Fixed `<sshx`: sshx is installed automatically inside the VPS, started in
  the background, and the bot waits for the real link.
- `auto.sh` installs sshx on the host too.
- Random IPv4 is now `78.23.0.<random last part>`.
- Offline self test: `.venv/bin/python selftest.py`

## Features

- `<create @user` builds a VPS in about a minute
- QEMU + KVM virtual machines, Docker containers as fallback
- One random IPv4 address per VPS: `78.23.0.4` to `78.23.0.239`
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
unzip GoatTheBot-v1.zip && cd novavps
bash auto.sh
```

`auto.sh` does these steps:

1. Installs `python3`, `pip`, `venv`, QEMU/KVM tools and Docker
2. Installs the `sshx` client on the host
3. Checks `/dev/kvm` and warns when KVM is missing
4. Creates `.venv` and installs `requirements.txt`
5. Runs the offline self test (`selftest.py`)
6. Asks for the token, owner ID, backend, IPv4 network and default plan
7. Writes `.env` (mode 600)
8. Stops an old bot process and runs `.venv/bin/python bot.py` in the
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

## Test it

The self test runs offline. It fakes `docker`, `ssh` and `qemu-img`, then
checks the real bot code: database repair and migration, IPv4 allocation,
VPS create / stop / start / restart / delete, sshx, the embeds and the
`<create` and `<sshx` commands.

```bash
.venv/bin/python selftest.py
```

It ends with `SELFTEST_OK` when every check passes.

## Commands

| Command | Who | What it does |
| --- | --- | --- |
| `<help` | all | Command menu, or `<help <command>` |
| `<vpslist` | all | List your VPS with IPv4 and status |
| `<manage` | all | Panel: start, stop, restart, SSHX |
| `<sshx` | all | Open an sshx.io terminal link |
| `<bio` | all | Live panel: running, stopped, owners, version |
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

1. The bot allocates one random IPv4 in `78.23.0.4` to `78.23.0.239`
2. It builds a qcow2 disk from a Debian cloud image
3. Cloud-init sets the hostname, the root password and the bot SSH key
4. QEMU boots the VM with `-enable-kvm -smp N -m RAM`
5. The VM gets the address through QEMU user networking (`dhcpstart`)
6. The bot installs sshx inside the VM and starts it detached
7. You get `https://sshx.io/s/...` and a full root shell in the browser

### Docker (main way)

Every VPS is one container of `DOCKER_IMAGE` (`hopingboyz/debian13vm` by
default). The bot runs the same command as the image author:

```bash
docker run -d --name <vps> --restart unless-stopped \
  --device /dev/kvm -p <a>:6080 -p <b>:2222 -p <c>:8006 \
  -v <vps>_data:/vm -e RAM=<ram> -e CPU=<cores> -e DISK=<disk> \
  -e ROOT_PASS=<password> -e VNC_PASS=<password> \
  -e BRAND_NAME=Debian -e BRAND_VERSION=13 hopingboyz/debian13vm
```

The bot fills in the name, three free ports and a random password. The
container also gets a random IPv4 from the `goatthebot-net` network, and
the bot installs sshx inside it.

`VPS_BACKEND=docker` is the default. Set `VPS_BACKEND=qemu` to use QEMU on
the host instead, or `VPS_BACKEND=auto` to use Docker when Docker is ready
and QEMU when it is not.

## One bot per folder

The bot takes a lock file (`data/bot.lock`). A second copy exits at once.
Two copies would answer every command twice and could make two VPS for one
`<create`. `bash stop.sh` also stops a copy that was started by hand.

## Access: sshx only

`<sshx` installs sshx inside the machine when it is missing, starts it in
the background, and returns a private, encrypted link:

```
https://sshx.io/s/AbC123XyZ#key
```

Open it in any browser to get the terminal. The link dies when you ask for
a new one (`<sshx` starts a fresh session each time) or when the VPS stops.
Keep it private: the link is the key.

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
.venv/bin/python selftest.py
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
| `VPS_BACKEND` | `docker` | `docker`, `qemu` or `auto` |
| `NET_SUBNET` | `78.23.0.0/24` | Pool for the random IPv4 |
| `IP_RANGE_LOW` / `IP_RANGE_HIGH` | `4` / `239` | Last part range |
| `MAX_VPS_PER_USER` | `1` | VPS limit per user |
| `VPS_TTL_DAYS` | `30` | Life of a new VPS |
| `RENEW_DAYS` | `30` | Days added by a renewal |
| `SSHX_WAIT_SECONDS` | `60` | Time to wait for the sshx link |
| `DOCKER_IMAGE` | `hopingboyz/debian13vm` | Image of every VPS |
| `DOCKER_VNC_PORT` | `6080` | Console port inside the container |
| `DOCKER_SSH_PORT` | `2222` | Port 2222 inside the container |
| `DOCKER_WEB_PORT` | `8006` | Web panel port inside the container |

## Files

```
auto.sh            installer: python3, QEMU/KVM, Docker, sshx, .env, start
start.sh           background start with python3 bot.py
stop.sh            stop the background bot
bot.py             entry point, presence with live counts, expiry watcher
config.py          reads .env / environment, version and defaults
database.py        SQLite: schema check, repair, VPS records, bot admins
node.py            processes, free ports, random IPv4, sshx scripts
vps_manager.py     picks the backend, creates and controls VPS
qemu_backend.py    QEMU + KVM virtual machines
docker_backend.py  Docker containers
utils.py           embeds, checks, formatting
cogs/core.py       help, ping, bio, stats, uptime, nodeinfo, invite
cogs/vps.py        create, vpslist, manage, sshx, delete, renew, ...
cogs/admin.py      admin add / remove / list
selftest.py        offline test of the whole bot
Dockerfile         bot image
docker-compose.yml Docker deploy
.env.example       all settings with defaults
```

## Troubleshooting

**`no such table: vps`.** Not possible in v1: the `vps` table is checked on
every command, not only at startup. If the file was deleted, emptied or
damaged, the table is built again and the same command is retried once. A
file that cannot be used is copied aside as `goatthebot.db.broken-<time>`.
The database path is printed at startup.

If `bot.log` still shows this error, look at these lines: they show the
exact path the bot uses. Start the bot from its own folder with
`bash stop.sh && bash start.sh`, so only one copy uses one database.

**`<create` says the backend is not ready.** Docker must be installed and
running. Check with `docker info`. For the QEMU backend the host also needs
`/dev/kvm`.

**One command answers twice, or `<create` makes two VPS.** Two bot copies
ran at the same time. Run `bash stop.sh`, then `bash start.sh`. The bot now
refuses to start twice from the same folder.

**`/dev/kvm: permission denied`.** Run the bot as root, or add the user to
group `kvm`: `usermod -aG kvm "$USER"`.

**Docker cannot create the network `goatthebot-net`.** The subnet is
already used on the host. Change `NET_SUBNET`, then run
`docker network rm goatthebot-net`.

**The VM does not answer.** The first boot installs cloud-init and can take
up to three minutes on a slow disk. Check `data/qemu/vms/<name>.log`.

**`sshx` gives no link.** The machine needs internet access and `curl` or
`wget`. The bot installs sshx itself on the first `<sshx`, then prints the
end of the sshx log when it cannot find a link. A stopped VPS cannot open a
session: start it first.

**Commands do nothing.** Turn on MESSAGE CONTENT INTENT, then restart the
bot with `bash stop.sh && bash start.sh`.

## Notes

- VM disks live in `data/qemu/vms`. `<delete` and `<reinstall` remove them.
- The first QEMU create downloads a ~350 MB cloud image once.
- The first Docker create pulls `debian:12-slim` once (~75 MB).
- Keep `.env` private. It holds the bot token.
- The bot uses standard Discord emojis, so embeds look the same on every
  server.
