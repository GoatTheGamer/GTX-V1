# Miracle VM1 (GTX-V1)

A Discord bot that sells and runs **real Linux servers** on a Docker host. Each
VPS is a systemd container built from an official Ubuntu or Debian image, with
its own SSH port, its own root password and a hard cap on the RAM and CPU you
sold it.

Runs on any Docker host, including **Alpine Linux** — no systemd, no
`systemctl`, no local Docker CLI needed by the bot itself.

---

## Quick start

```sh
cp .env.example .env
# set DISCORD_TOKEN, BOT_OWNER_ID, PUBLIC_HOST
docker compose up -d --build
```

On Alpine the host prerequisites are:

```sh
apk add docker docker-cli-compose
rc-update add docker default
rc-service docker start
```

Docker Desktop users: Settings → Resources → enable the Docker socket mount,
then `docker compose up -d --build` from this folder.

Discord Developer Portal → your app → **Bot**:
* enable **Message Content Intent** and **Server Members Intent**
* invite it with `bot` + `applications.commands`

---

## `>create @user` — the deployment wizard

Staff run `>create @user` and the bot posts a live wizard. Nothing is deployed
until **Deploy** is pressed.

1. **Node** — where it runs (skipped when you only configured one node).
2. **Software** — the operating system:

   | Choice | Base image |
   | --- | --- |
   | Ubuntu 22.04 | `ubuntu:22.04` |
   | Ubuntu 24.04 | `ubuntu:24.04` |
   | Debian 12 | `debian:12` |
   | Debian 13 | `debian:13` |

3. **Set specs** — a form, in the units people actually type:
   * RAM: `4G`, `512M` (a bare `4` means 4 GB)
   * Disk: `40G`, `1T`
   * Cores: `2`
4. **Auto-renew** — toggle on/off.
5. **Deploy** — builds the image on first use of that OS (a few minutes), then
   boots the container, DMs the credentials and starts installing sshx.

### What a VPS actually is

* The image in `docker/vps-systemd.Dockerfile` is built once per OS and tagged
  `miracle-vps:<distro>`. It installs `systemd`, `systemd-sysv` and
  `openssh-server`, enables `ssh.service` and boots `/sbin/init`.
* The container runs **privileged** with `cgroupns=host` and a writable
  `/sys/fs/cgroup`, plus the tmpfs mounts systemd needs — so `systemctl`,
  `service`, `journalctl` and unit files all work inside the VPS.
* **Only its own RAM**: `mem_limit` and `memswap_limit` are both the sold
  amount, so it cannot spill into the host or swap for more. CPU is capped with
  `cpu_quota`/`cpu_period` from the core count.
* Disk is passed to Docker as `storage_opt size=<disk>G`. On hosts whose storage
  driver supports quotas (xfs + pquota, btrfs) that is a hard limit; on plain
  overlay2 Docker ignores it and the value is the advertised allocation only.

---

## Commands

| Command | Who | What it does |
| --- | --- | --- |
| `>create @user` | staff | Deployment wizard: node → OS → specs |
| `>reinstall @user` | staff | Delete the VPS and deploy a fresh one (same OS + plan, new passwords/ports) |
| `>repair [@user]` | staff | Reinstall sshx inside the VPS |
| `>delete vps @user` / `>delete vps all` | staff | Remove one VPS or everything |
| `>renew @user <y\|n>` | staff | Toggle auto-renew and reset the timer |
| `>vpslist` | staff | Every VPS with live status |
| `>stats` | staff | Engine status (host hardware is never shown) |
| `>admin add/remove/list` | owner | Manage staff |
| `>manage [@user]` | owner/staff | Control panel |
| `>myvps` | owner | Your VPS at a glance |
| `>ssh [@user]` | owner/staff | SSH host, port and root password by DM |
| `>sshx [@user]` | owner/staff | Browser terminal link by DM |
| `>start` / `>stop` / `>restart` | owner/staff | Power actions |
| `>ping` / `>uptime` / `>help` | everyone | Info |

**Panel buttons:** `SSHX` (sshx link in DM) · `SSH` (credentials in DM) ·
`START` · `STOP` · `RESTART`. Panels are registered at startup, so they keep
working after a restart.

Members only ever see their own plan — RAM, cores, disk, OS, node label, port.
Host CPU, RAM, kernel and OS are never displayed anywhere.

---

## sshx (browser terminal)

`>create` installs sshx inside the VPS in the background and DMs the owner a
link like `https://sshx.io/s/xxxxxxxx#token`. Pressing **SSHX** runs sshx again
inside that container and sends the fresh link to the owner's DMs — the link is
never posted in a channel.

If sshx never appears:

```sh
sudo ./scripts/fix.sh --live          # every VPS, install + start + print links
sudo ./scripts/fix.sh --live gtx-abc-1234
sudo ./scripts/fix.sh --list
sudo ./scripts/fix.sh --rebuild       # also rebuild + restart the bot
```

The scripts are plain POSIX `sh`, so they work on Alpine (busybox ash).

---

## Nodes

`NODES` in `.env` is the node list the wizard offers:

```env
NODES=main
NODES=main,node-2=tcp://10.0.0.5:2375
NODES=eu=unix:///var/run/docker.sock,us=ssh://root@10.0.0.9
```

A bare name uses the daemon the bot is mounted onto. `name=url` points at a
remote Docker endpoint (make sure it is authenticated — a plain TCP socket is
root on that machine).

---

## Scripts

| Script | Where | Purpose |
| --- | --- | --- |
| `scripts/bootstrap-vps.sh` | inside the VPS | installs/starts sshx, reports `MIRACLE_*` lines |
| `scripts/fix.sh` | Docker host | repairs sshx in every VPS |
| `scripts/token-fix.sh` | Docker host | fixes `Improper token has been passed` |
| `scripts/update.sh` | Docker host | updates the whole bot: files, image, container |
| `docker/vps-systemd.Dockerfile` | build host | recipe for the customer images |

---

## Updating

One command, on the Docker host, in the bot folder:

```sh
./scripts/update.sh                       # rebuild the image, restart, keep data
./scripts/update.sh --from GTX-V1.zip     # install a newer package, then rebuild
./scripts/update.sh --images              # also pre-build the four VPS images
./scripts/update.sh --check               # show what it would do, change nothing
./scripts/update.sh --no-deploy           # copy files only
./scripts/update.sh --no-backup
```

What it does:

1. backs up `.env`, `data/` and the current code to `backups/miracle-<date>.tar.gz`
2. with `--from`, unpacks the package and replaces the code (`bot.py`, `core/`,
   `cogs/`, `scripts/`, `docker/`, `Dockerfile`, `requirements.txt`)
3. keeps your `.env`, `data/` (VPS records and passwords) untouched, and never
   overwrites a customised `docker-compose.yml` — the new one lands next to it
   as `docker-compose.yml.new`
4. rebuilds the bot image, recreates the container and waits until it is
   `running`, then prints the last log lines

It updates the folder the script lives in, so run the copy that belongs to your
install. Alpine needs `apk add docker docker-cli-compose unzip`.

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `Improper token has been passed` / `401 Unauthorized` | run `./scripts/token-fix.sh` (verifies the token, rewrites `.env`, recreates the container) |
| `Cannot reach the Docker daemon` at startup | `/var/run/docker.sock` not mounted, or the process lacks permission |
| Image build fails | the host needs internet access to pull `ubuntu:22.04` / `debian:13`; check `docker pull debian:13` by hand |
| `systemctl` fails inside the VPS | the container must run privileged with `cgroupns=host` (the bot does this) — do not `docker run` it by hand |
| `sshx did not publish a link` | `sudo ./scripts/fix.sh --live`, then `>repair @user`; check the VPS can reach the internet |
| sshx link missing for one VPS only | `>repair @user`, or `./scripts/fix.sh --live <container>` |
| Buttons say "interaction failed" | the bot restarted before the panel was registered — run `>manage` once |
| `Cannot read the VPS bootstrap script` | rebuild the bot: `docker compose up -d --build` |
| User gets no DMs | they must allow DMs from server members |

---

## Project layout

```
GTX-V1/
├── bot.py                    # entrypoint, intents, error handling, panel restore
├── core/
│   ├── config.py             # environment settings + node list
│   ├── distros.py            # Ubuntu/Debian catalogue
│   ├── docker_manager.py     # Docker calls per node, image builds, systemd flags
│   ├── provisioning.py       # root password + sshx after a deployment
│   ├── store.py              # JSON persistence
│   ├── ui.py                 # premium embeds + persistent button views
│   ├── checks.py             # staff check
│   └── utils.py              # size parsing (`4G`, `40G`), formatting
├── cogs/
│   ├── vps.py                # create wizard, reinstall, manage, ssh, sshx, power
│   ├── admin.py              # admin, delete, renew, vpslist, stats
│   ├── general.py            # help, ping, uptime
│   └── tasks.py              # renewals, expiry, sshx self-healing
├── docker/
│   └── vps-systemd.Dockerfile
├── scripts/
│   ├── bootstrap-vps.sh
│   ├── fix.sh
│   ├── token-fix.sh
│   └── update.sh
├── VERSION
├── Dockerfile
├── docker-compose.yml
└── .env.example
```

Secrets live in `.env` and `data/data.json` (root passwords). Both are
git-ignored — never share them.
