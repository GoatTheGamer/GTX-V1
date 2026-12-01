# Miracle VM1

A premium Discord bot that deploys real KVM virtual machines for your members.
One command (`>create @user`), one specification, four operating systems, and a
control panel with buttons.

- **Engine** — Docker. Every machine is one container built from a
  *QEMU-in-Docker* image, so it boots a real virtual machine with its own
  kernel and disk.
- **Specification** — the same for everybody: **128 GB RAM · 4 vCPU · 150 GB
  disk**. No wizard steps, no per-member differences.
- **Systems** — Ubuntu 22.04, Ubuntu 24.04, Debian 12, Debian 13.
- **Access** — SSH with a randomly generated root password (sent by DM) and an
  **sshx** browser terminal that is installed inside the guest automatically.
- **Protection** — if somebody powers the machine off from inside, it is frozen
  and marked suspended instead of being lost. `RESUME` brings it straight back.
- **No VNC.** Only SSH is published; there is no VNC port anywhere.

## Install

On a fresh Debian/Ubuntu host (root, with `/dev/kvm` available):

```sh
sudo ./scripts/install.sh
```

The installer asks for everything it needs — bot token, your Discord user ID,
public IP, prefix, the machine spec, optional alert channel — then it installs
Docker and Python, creates the virtualenv, writes `.env` (mode 600), registers
the `miracle` systemd service, starts it and **shows the live logs**.

Day-to-day:

```sh
systemctl status miracle      # is it running?
journalctl -u miracle -f      # live logs
systemctl restart miracle     # after editing .env
sudo ./scripts/update.sh      # refresh dependencies + restart
sudo ./scripts/token-fix.sh   # replace the token
./scripts/fix.sh --diagnose   # docker, KVM, images, fleet, logs
```

## Commands

Members:

| Command | What it does |
| --- | --- |
| `>manage [@user]` | control panel with buttons |
| `>myvps` | quick status of your machine |
| `>info [@user]` | full details |
| `>ssh [@user]` | SSH credentials by DM |
| `>sshx [@user]` | browser terminal link by DM |
| `>password [@user]` | rotate the root password |
| `>suspend` / `>resume` | freeze / continue |
| `>restart` | reboot |
| `>repair` | bring it back, re-apply hostname, reinstall sshx |

Staff:

| Command | What it does |
| --- | --- |
| `>create @user` | deploy the standard machine (pick the OS) |
| `>reinstall @user` | wipe and rebuild with a new password |
| `>stop [@user]` | power down gently (disk kept) |
| `>logs [@user]` | last container output |
| `>delete vps @user\|all` | delete one machine or everything |
| `>renew @user <y\|n>` | toggle auto-renew, reset the timer |
| `>vpslist` | every machine with live state |
| `>images` | configured OS images and whether they are pulled |
| `>stats` | engine and fleet status |

Owner: `>admin add|remove|list`.

**Panel buttons:** `SSH` · `SSHX` · `SUSPEND` · `RESUME` · `RESTART` · `REFRESH`.

## What a machine looks like

```
docker run -d --name MIRACLE482913 --restart unless-stopped \
  --device /dev/kvm -p 22005:2222 -v MIRACLE482913_data:/vm \
  -e RAM=131072 -e CPU=4 -e DISK=150 -e ROOT_PASS=<random> \
  -e BRAND_NAME=Debian -e BRAND_VERSION=13 hopingboyz/debian13vm
```

The name is random (`MIRACLE` + six digits) and never contains a Discord
username. The guest hostname is set to the same value, so the prompt reads:

```
root@MIRACLE482913:~#
```

Because the guest is a real VM, `free -h`, `df -h`, `nproc` and `neofetch`
report **that machine's** 128 GB / 4 cores / 150 GB, never the host's.

## sshx (browser terminal)

After a machine boots, the bot logs into the guest over SSH, sets the hostname
and installs `sshx` inside it. Press **SSHX** (or run `>sshx`) and the bot
starts a session and DMs the link — a full root shell in the browser, no SSH
client needed. The link only ever leaves the bot by DM, and pressing SSHX again
replaces the session with a fresh link.

## Exit detector

Docker's `unless-stopped` policy restarts a container after an in-guest
shutdown, and that bumps the container's restart counter. The watchdog polls
every `WATCH_INTERVAL` seconds; when the counter jumps, or the container is
paused outside the panel, the machine is:

1. **frozen** (`docker pause`) so nothing else can touch it,
2. marked **suspended** with the reason,
3. reported to the owner by DM (and to `ALERT_CHANNEL_ID` if set).

`RESUME` continues exactly where it stopped. Turn it off with
`SUSPEND_ON_EXIT=false`.

## Operating systems

| OS | Image | Override |
| --- | --- | --- |
| Ubuntu 22.04 LTS | `hopingboyz/ubuntu22.04` | `IMAGE_UBUNTU2204` |
| Ubuntu 24.04 LTS | `hopingboyz/ubuntu` | `IMAGE_UBUNTU2404` |
| Debian 12 | `hopingboyz/debain12` | `IMAGE_DEBIAN12` |
| Debian 13 | `hopingboyz/debian13vm` | `IMAGE_DEBIAN13` |

Images are pulled on first use. `>images` shows what is configured and what is
already on disk. If a tag publishes a different release, point the matching
`IMAGE_...` variable at the tag you want — no code change needed.

## Files

```
bot.py                  the bot, its error handling and startup checks
core/config.py          every setting, read from .env
core/distros.py         the four images
core/docker_manager.py  containers, ports, guest SSH, sshx, suspend
core/provisioning.py    boot wait, hostname, sshx install
core/store.py           JSON records (disk 600) for machines and staff
core/ui.py              embeds and the panel
cogs/vps.py             create wizard, credentials, sshx, power, repair
cogs/tasks.py           exit detector and renewals
cogs/admin.py           fleet, engine, images, delete, renew
scripts/install.sh      interactive installer + systemd service
scripts/fix.sh          diagnostics
scripts/update.sh       dependency refresh + restart
scripts/token-fix.sh    token rotation
```

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `/dev/kvm is missing` | enable virtualisation (or nested KVM) on the host |
| `Could not pull <image>` | check the tag, then set `IMAGE_<OS>` in `.env` |
| `Deployment failed` | `./scripts/fix.sh --logs <container>` |
| Machine online but no SSH | wait ~1 minute, then `>repair @user` |
| `sshx did not publish a link` | guest cannot reach sshx.io — `>repair @user`, then retry |
| `SSH refused the root password` | `>reinstall @user` (rebuilds with a new random password) |
| DM never arrives | the member must allow DMs from your server |

## Security notes

- Root passwords are random for every machine and only ever sent by DM.
- Only the SSH port is published; VNC is never exposed.
- `.env` and `data/data.json` contain secrets — keep them out of git and
  never publish them.
- Members can only act on their own machine; staff can act on any.
