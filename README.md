# NovaVPS

A premium Discord bot that deploys and controls VPS instances with Docker.
It runs on plain Python 3, needs no KVM and starts a new VPS in seconds.

Prefix: `<`

## Features

- Create a VPS for any user with one command
- Control panel with buttons: start, stop, restart, SSH
- SSH details, password reset and clean reinstall
- Expiry date, renewal direct message with a button, auto stop on expiry
- Node information: CPU, RAM, disk, load, Docker
- Bot admins, action log channel and premium embeds with standard emojis
- Installer script that does everything, plus Docker and systemd support

## Quick start (VPS, no KVM needed)

```bash
unzip novavps.zip && cd novavps
bash auto.sh
```

`auto.sh` does these steps:

1. Installs `python3`, `pip`, `venv` and Docker (if you agree)
2. Creates `.venv` and installs `requirements.txt`
3. Asks for the token, owner ID, prefix and default plan
4. Writes `.env` (mode 600)
5. Installs and starts the systemd service `novavps`

After that, turn on the two privileged intents in the Discord developer
portal (Bot tab): **MESSAGE CONTENT INTENT** and **SERVER MEMBERS INTENT**.
Prefix commands do not work without the message content intent.

## Commands

| Command | Who | What it does |
| --- | --- | --- |
| `<help` | all | Command menu, or `<help <command>` |
| `<vpslist` | all | List your VPS |
| `<manage` | all | Panel: start, stop, restart, SSH |
| `<sshx` | all | SSH host, port, user, password |
| `<create @user [ram] [cores] [disk]` | admin | Build a VPS (MB / vCPU / GB) |
| `<delete @user` | admin | Delete a VPS (with confirmation) |
| `<renew dm @user` | admin | Send a renewal DM with a button |
| `<extend @user [days]` | admin | Add days without the DM |
| `<reinstall @user` | admin | Clean rebuild and new password |
| `<suspend @user` / `<resume @user` | admin | Lock or unlock a VPS |
| `<resetpw @user` | admin | New random password |
| `<info @user` | admin | Full VPS details |
| `<refresh` | admin | Read real container state |
| `<nodeinfo` | admin | All specs of this node |
| `<admin add/remove/list` | admin | Manage bot admins |
| `<stats`, `<ping`, `<uptime`, `<support` | all | Bot information |
| `<invite` | owner | Bot invite link |

Aliases: `<list`, `<myvps`, `<servers`, `<panel`, `<control`, `<ssh`,
`<deploy`, `<new`, `<destroy`, `<rebuild`, `<lock`, `<unlock`, `<password`.

## How a VPS works

Each VPS is one Docker container that runs an SSH server
(`lscr.io/linuxserver/openssh-server`). The bot gives the container:

- a RAM limit and a CPU limit (`--memory`, `--cpus`)
- a disk limit (`--storage-opt size=` when the node supports it)
- one free host port that is mapped to the container port 2222
- a random root password

The user logs in with `ssh root@NODE_IP -p PORT`. No KVM, no VM boot time.

## Deploy options

### 1. Installer (recommended)

```bash
bash auto.sh
```

### 2. systemd by hand

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # then edit TOKEN, OWNER_ID
sudo cp novavps.service /etc/systemd/system/   # optional helper
sudo systemctl enable --now novavps
```

Run in the foreground with:

```bash
.venv/bin/python bot.py
```

### 3. Docker Compose

```bash
cp .env.example .env       # edit TOKEN, OWNER_ID, PUBLIC_IP
docker compose up -d --build
docker compose logs -f
```

The bot needs `/var/run/docker.sock` to create the VPS containers on the
host. Set `PUBLIC_IP` to the node IP so the SSH commands are correct.

### 4. QEMU

Not used. A full virtual machine needs KVM for good speed, and a cold boot
takes more than two minutes on a small VPS. Docker starts an SSH host in
about two seconds, so Docker is the fast and light option here.

## Required intents and permissions

In the Discord developer portal, Bot tab:

- MESSAGE CONTENT INTENT: on
- SERVER MEMBERS INTENT: on
- Public bot: off if the bot is private

The bot only needs the `Send Messages` and `Embed Links` permissions.

## Files

```
auto.sh            installer: python3, pip, requirements, .env, systemd
bot.py             entry point, error handler, expiry watcher
config.py          reads .env / environment
database.py        SQLite: VPS records, bot admins
vps_manager.py     Docker commands: create, start, stop, delete
utils.py           embeds, checks, formatting
cogs/core.py       help, ping, stats, uptime, nodeinfo, invite
cogs/vps.py        create, vpslist, manage, sshx, delete, renew, ...
cogs/admin.py      admin add / remove / list
Dockerfile         bot image
docker-compose.yml Docker deploy
.env.example       all settings with defaults
```

## Troubleshooting

**`Docker not found` in the log.** Install Docker and start it:
`curl -fsSL https://get.docker.com | sh && systemctl enable --now docker`.

**Commands do nothing.** Turn on MESSAGE CONTENT INTENT, then restart the bot.

**Disk limit is ignored.** `--storage-opt` needs overlay2 with project
quotas. The bot retries without the quota if the node rejects it.

**SSH port closed.** Open the port range in the firewall, for example
`ufw allow 21000:29999/tcp`.

**`<create` says the token is missing.** Run `bash auto.sh` again, or edit
`.env` and restart the service.

## Notes

- VPS data lives inside the container. `<delete` and `<reinstall` remove it.
- Keep `.env` private. It holds the bot token.
- The bot uses standard Discord emojis, so embeds look the same on every
  server.
