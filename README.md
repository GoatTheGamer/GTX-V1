# Miracle Cloud — Incus VPS Bot

Discord-controlled Linux **system containers** using Incus. This build does not use Docker, QEMU, or KVM. Containers share the host kernel; they are not full virtual machines. SSHX is the terminal-access method, and the web panel has been removed.

## Defaults

- RAM: `8192` MB (8 GB)
- CPU: 4 cores
- Disk: 80 GB (requires an Incus storage pool that supports root-disk quotas)
- RAM values are interpreted in MB when entered as an integer MB value and converted exactly for GB-style input by the bot's parser (for example, 6 GB → 6144 MB).
- Incus bridge networking allocates private addresses via its DHCP service; this backend does not assign a manually random IP.
- Owner-only branding commands: `>botname [name]` and `>botlogo [url]`. Discord may rate-limit username/avatar changes.

## Install

On a supported Ubuntu/Debian host, from the extracted project directory:

```bash
sudo ./scripts/install.sh
```

The installer sets up Python, the Incus runtime where available, an Incus default storage/bridge configuration, the virtual environment, `.env`, and an optional systemd service. Review `.env` before starting the bot. If Incus is already installed and initialized, it will be reused.

You can install/initialize only the Incus runtime with:

```bash
sudo ./scripts/install-incus.sh
```

## Host requirements and limitations

- Root/admin access to a functioning Incus daemon. The host must allow Linux namespaces, cgroups, and bridge networking. Nested/locked-down containers may block these features.
- For enforceable 80 GB root-disk quotas, configure a quota-capable Incus storage pool (for example ZFS, Btrfs, or LVM). A plain directory pool may not enforce per-instance disk size.
- The `images:` remote must be available to Incus. First launch downloads the selected Debian/Ubuntu image.
- SSHX needs outbound internet access from the container.
- Incus may assign private IPv4 addresses through its bridge DHCP. A private address alone is not publicly reachable without routing or a tunnel.
- Existing Docker/QEMU VPS instances are not migrated automatically. Back up their data before changing engines.

## Useful commands

- `>create @user [ram] [cpu] [disk]` — create a container
- `>spec [ram] [core] [disk]` — change its specification
- `>sshx` — open a new browser terminal
- `>botname [name]` — change bot username/branding
- `>botlogo [url]` — change bot avatar/branding

