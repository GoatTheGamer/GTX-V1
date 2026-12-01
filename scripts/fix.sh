#!/bin/sh
# Troubleshooting helper.
#   ./scripts/fix.sh --list                 every machine container
#   ./scripts/fix.sh --logs <name>          last lines of a machine's container
#   ./scripts/fix.sh --shell <name>         shell inside the guest over SSH
#   ./scripts/fix.sh --stop <name>          stop a machine container
#   ./scripts/fix.sh --diagnose             docker, KVM, images, service
#   ./scripts/fix.sh --pull                 pull every OS image
#   ./scripts/fix.sh --restart              restart the bot service

set -eu

APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
SERVICE="miracle"

say() { printf '\033[1;36m==>\033[0m %s\n' "$1"; }
die() { printf '\033[1;31m[x]\033[0m %s\n' "$1" >&2; exit 1; }

need_docker() { command -v docker >/dev/null 2>&1 || die "Docker is not installed"; }

images() {
    printf '%s\n' \
        "hopingboyz/ubuntu22.04" \
        "hopingboyz/ubuntu" \
        "hopingboyz/debain12" \
        "hopingboyz/debian13vm"
}

case "${1:-}" in
    --list)
        need_docker
        docker ps -a --filter "label=miracle.managed=1" \
            --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
        ;;
    --logs)
        need_docker
        [ -n "${2:-}" ] || die "Usage: ./scripts/fix.sh --logs <container>"
        docker logs --tail 60 "$2"
        ;;
    --shell)
        need_docker
        [ -n "${2:-}" ] || die "Usage: ./scripts/fix.sh --shell <container>"
        port=$(docker port "$2" 2222/tcp 2>/dev/null | head -n1 | sed 's/.*://')
        [ -n "$port" ] || die "No published SSH port on $2"
        printf 'Connecting to the guest on 127.0.0.1:%s (root)\n' "$port"
        exec ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -p "$port" root@127.0.0.1
        ;;
    --stop)
        need_docker
        [ -n "${2:-}" ] || die "Usage: ./scripts/fix.sh --stop <container>"
        docker stop -t 20 "$2"
        ;;
    --diagnose)
        say "Bot service"
        systemctl is-active "$SERVICE" || true
        say "Docker"
        if command -v docker >/dev/null 2>&1; then
            docker version --format 'client/server: {{.Client.Version}} / {{.Server.Version}}' 2>/dev/null || \
                printf 'the daemon is not answering\n'
        else
            printf 'docker is not installed\n'
        fi
        say "KVM"
        if [ -e /dev/kvm ]; then printf '/dev/kvm present\n'; else printf '/dev/kvm MISSING\n'; fi
        say "Images"
        if command -v docker >/dev/null 2>&1; then
            for image in $(images); do
                if docker image inspect "$image" >/dev/null 2>&1; then
                    printf '  pulled   %s\n' "$image"
                else
                    printf '  missing  %s\n' "$image"
                fi
            done
        fi
        say "Fleet"
        if command -v docker >/dev/null 2>&1; then
            docker ps -a --filter "label=miracle.managed=1" --format '  {{.Names}}  {{.Status}}'
        fi
        say "Bot logs"
        journalctl -u "$SERVICE" -n 20 --no-pager || true
        ;;
    --pull)
        need_docker
        for image in $(images); do
            say "Pulling $image"
            docker pull "$image" || printf '  could not pull %s\n' "$image"
        done
        ;;
    --restart)
        systemctl restart "$SERVICE"
        journalctl -u "$SERVICE" -n 20 --no-pager || true
        ;;
    *)
        sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'
        ;;
esac
