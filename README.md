# Miracle VM1 (GTX-V1)

A Discord bot that deploys and runs **real Debian 13 virtual machines with
QEMU/KVM**. No Docker, no container pretending to be a server: every machine is
a QEMU process with its own kernel, its own qcow2 disk, its own SSH port and
hardware virtualisation through `/dev/kvm`.

Three things make it different from a normal panel:

* **Exit detector** — if a machine is powered off from inside, killed or
  crashes, the bot **suspends** it instead of losing it. RAM and disk stay
  exactly as they were, and one button brings it back.
* **Browser terminal (sshx)** — one button installs `sshx` inside the guest and
  DMs the owner a link to a full root shell in the browser, no SSH client
  needed.
* **Ultra premium Discord UI** — live state, RAM usage, protection status and
  one-tap SSH, terminal, suspend, resume, restart.

---

## How a machine is created

`>create @user` → wizard → **Deploy** runs, per machine:

```sh
qemu-img create -f qcow2 -F qcow2 -b debian-13-genericcloud-amd64.qcow2 \
  /var/lib/miracle/vms/<name>/disk.qcow2 64G

qemu-system-x86_64 -name <name>,process=miracle-<name> \
  -machine q35,accel=kvm -cpu host -smp 4 -m 8192 \
  -drive file=.../disk.qcow2,if=virtio,format=qcow2,cache=writeback \
  -drive file=.../seed.iso,media=cdrom,readonly=on \
  -netdev user,id=net0,hostfwd=tcp:0.0.0.0:22001-:22 \
  -device virtio-net-pci,netdev=net0 \
  -display none -serial file:.../console.log \
  -qmp unix:.../qmp.sock,server=on,wait=off \
  -no-shutdown -daemonize -pidfile .../qemu.pid
```

* The **disk** is a thin overlay on the official Debian 13 cloud image
  (downloaded once into `IMAGE_DIR`).
* The **root password and hostname** come from a cloud-init seed ISO
  (`user-data` + `meta-data`) built with `xorriso`.
* **SSH** is forwarded from a free host port (`SSH_PORT_BASE`, 22000+) to the
  guest's port 22.
* **`-no-shutdown`** is what makes the detector possible: when the guest powers
  itself off, QEMU keeps the guest and its memory instead of vanishing.
* **QMP** (`qmp.sock`) is the control channel: status, `stop` (suspend),
  `cont` (resume), `system_reset` (restart), `system_powerdown` + `quit`
  (intentional power off).

---

## Quick start (host install, no Docker)

```sh
unzip GTX-V1.zip
cd GTX-V1
sudo ./scripts/install.sh        # QEMU, xorriso, python venv, service, folders
nano .env                        # DISCORD_TOKEN, BOT_OWNER_ID, PUBLIC_HOST
```

Alpine:

```sh
sudo rc-service miracle restart
tail -f /var/log/miracle-vm1.log
```

Debian / Ubuntu:

```sh
sudo systemctl restart miracle-vm1
journalctl -u miracle-vm1 -f
```

Discord Developer Portal → your app → **Bot**: enable **Message Content
Intent** and **Server Members Intent**, then invite it with `bot` +
`applications.commands`.

**Host requirements:** a kernel with KVM (`ls -l /dev/kvm`), `qemu-system-x86_64`,
`qemu-img`, `xorriso`, Python 3.10+, and port range `SSH_PORT_BASE` +
`PORT_SPAN` open in the firewall.

---

## The exit detector

The watchdog looks at every machine every `WATCH_INTERVAL` seconds (20 by
default). A machine that the bot believes is running but that QEMU reports as

| QEMU state | Meaning | What happens |
| --- | --- | --- |
| `shutdown` | somebody ran `poweroff` / `halt` / `shutdown` inside the guest | frozen, marked **suspended**, owner and staff are told |
| `stopped` | the QEMU process disappeared | marked **suspended** |
| `crashed` | guest panic / internal error | marked **suspended** |
| `paused` | paused outside the panel | marked **suspended** |

Nothing is deleted. The disk and the guest memory are kept, and **RESUME**
(panel button or `>resume`) continues the same session — for a guest that
powered off, it boots it again from the same disk.

Set `SUSPEND_ON_EXIT=false` in `.env` to disable the behaviour. Add
`ALERT_CHANNEL_ID=<channel id>` to post every catch in a staff channel as well
as in the owner's DMs.

---

## Browser terminal (sshx)

Press **TERMINAL** on the panel, or run `>sshx [@user]`. The bot logs into the
machine over SSH with the root password cloud-init applied, installs `sshx`
from `https://sshx.io/get` **inside the guest** (not on the host), starts a
session and DMs the owner a link like `https://sshx.io/s/abc123#key`.

Nothing runs on your host and nothing is exposed except that one link. Pressing
**TERMINAL** again replaces the session with a fresh link, and the link only
ever leaves the bot by DM.

sshx needs two things: the guest needs outbound internet access to `sshx.io`,
and the machine must be running (resume it first if it is suspended).

---

## Commands

| Command | Who | What it does |
| --- | --- | --- |
| `>create @user` | staff | Deployment wizard: node → specs → deploy |
| `>reinstall @user` | staff | Delete the machine and build a fresh one |
| `>repair [@user]` | staff | Resume/boot a machine and check SSH |
| `>delete vps @user` / `>delete vps all` | staff | Remove machines (disk included) |
| `>renew @user <y\|n>` | staff | Toggle auto-renew and reset the timer |
| `>vpslist` | staff | Every machine with live state and port |
| `>stats` | staff | QEMU engine, KVM, image cache, fleet |
| `>admin add/remove/list` | owner | Manage staff |
| `>manage [@user]` | owner/staff | Control panel |
| `>myvps` | owner | Your machine at a glance |
| `>ssh [@user]` | owner/staff | SSH credentials by DM |
| `>sshx [@user]` | owner/staff | sshx browser terminal link by DM |
| `>suspend [@user]` | owner/staff | Freeze the machine (memory kept) |
| `>resume [@user]` | owner/staff | Continue a suspended machine |
| `>start` / `>stop` / `>restart` | owner/staff | Power actions |
| `>ping` / `>uptime` / `>help` | everyone | Info |

**Panel buttons:** `SSH` · `SUSPEND` · `RESUME` · `TERMINAL` (sshx) ·
`RESTART` · `REFRESH`.
Panels are registered at startup, so they keep working after a restart.

Members only see their own plan — RAM, cores, disk, image, node label, port.
Host CPU, RAM, kernel and disk are never displayed.

---

## Limits

| Resource | Range |
| --- | --- |
| RAM | 1 – 128 GB (passed to QEMU as `-m`) |
| CPU | 1 – 16 vCPU (`-smp`) |
| Disk | 8 – 500 GB (qcow2 virtual size) |

QEMU only ever gets what was sold: the guest cannot borrow memory from the
host, because it is a real virtual machine with a fixed RAM size.

---

## Scripts

| Script | Purpose |
| --- | --- |
| `scripts/install.sh` | install QEMU + Python, create the venv, folders and service |
| `scripts/update.sh` | back up, install a newer package, update deps, restart |
| `scripts/fix.sh` | list machines, read a guest console, stop a machine, diagnose |
| `scripts/token-fix.sh` | fix a broken `DISCORD_TOKEN` in `.env` |

All of them are plain POSIX `sh`, so they work on Alpine (busybox ash).

```sh
./scripts/fix.sh --list
./scripts/fix.sh --diagnose
./scripts/fix.sh --console gtx-alice-1234
./scripts/fix.sh --stop gtx-alice-1234
./scripts/update.sh --check
```

---

## Updating

```sh
./scripts/update.sh                       # files + deps + restart
./scripts/update.sh --from GTX-V1.zip     # install a newer package first
./scripts/update.sh --check               # show what it would do
./scripts/update.sh --no-restart          # files only
```

Backups land in `backups/miracle-<date>.tar.gz` (`.env`, `data/`, code).
Machines live in `VM_DIR` and are never touched by an update.

---

## Moving from 3.x (the Docker version)

3.x ran every VPS as a Docker container from `hopingboyz/debian13vm`. 4.x runs
QEMU directly, so old containers must be recreated:

1. keep a copy of the old records:
   ```sh
   docker cp miracle-vm1:/app/data/data.json ./data-3x.json
   docker compose down
   ```
2. run `sudo ./scripts/install.sh`, then `sudo ./scripts/update.sh`
3. recreate each member's machine with `>create @user` (same specs)

Old containers and volumes can be removed with
`docker rm -f $(docker ps -aq --filter label=miracle.vps=1)` once the new
machines are up.

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `QEMU refused to boot` / `KVM not available` | `ls -l /dev/kvm` must exist; enable VT-x/AMD-V or nested virtualisation |
| `Could not download the Debian 13 cloud image` | no outbound HTTPS; download the qcow2 by hand into `IMAGE_DIR` |
| `No ISO builder found` | `apk add xorriso` / `apt install xorriso` |
| Machine boots but SSH refuses | give it another minute; check `./scripts/fix.sh --console <name>` |
| `token-fix.sh` | run it after resetting the token in the Developer Portal |
| Buttons say "interaction failed" | the bot restarted before panels were registered — run `>manage` once |
| User gets no DMs | they must allow DMs from server members |
| `sshx did not publish a link` | the guest cannot reach sshx.io, or the install failed — check `./scripts/fix.sh --console <name>` |
| `SSH refused the root password` | the machine was built before its password was stored — `>reinstall @user` |
| Port already in use | the picker skips used ports; widen `PORT_SPAN` if the pool is full |

---

## Project layout

```
GTX-V1/
├── bot.py                    # entrypoint, intents, error handling, panel restore
├── core/
│   ├── config.py             # settings: dirs, qemu binaries, limits, detector
│   ├── distros.py            # the Debian 13 cloud image definition
│   ├── qemu_manager.py       # qemu-img, cloud-init, QMP, suspend/resume, ports
│   ├── provisioning.py       # boot + SSH watching, "your machine is ready" DM
│   ├── store.py              # JSON persistence (state, suspend reason, events)
│   ├── ui.py                 # premium embeds + persistent control panel
│   ├── checks.py             # staff check
│   └── utils.py              # size parsing (`8G`), formatting
├── cogs/
│   ├── vps.py                # create wizard, reinstall, panel, ssh, power, suspend
│   ├── admin.py              # admin, delete, renew, vpslist, stats
│   ├── general.py            # help, ping, uptime
│   └── tasks.py              # exit detector + renewals
├── scripts/
│   ├── install.sh
│   ├── update.sh
│   ├── fix.sh
│   └── token-fix.sh
├── VERSION
└── .env.example
```

Secrets live in `.env` and `data/data.json` (root passwords). Both are
git-ignored — never share them.
