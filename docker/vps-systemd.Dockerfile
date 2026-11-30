# ===========================================================================
#  Miracle VM1 - customer VPS image
#
#  Built once per operating system the bot offers and tagged
#  `miracle-vps:<distro>`.  Every image boots real systemd as PID 1 and ships
#  OpenSSH, so a customer gets a genuine Linux server, not a bare container.
#
#     docker build -f docker/vps-systemd.Dockerfile \
#         --build-arg BASE_IMAGE=debian:13 -t miracle-vps:debian-13 .
# ===========================================================================
ARG BASE_IMAGE=debian:13
FROM ${BASE_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive \
    container=docker \
    LANG=C.UTF-8

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        systemd \
        systemd-sysv \
        dbus \
        openssh-server \
        iproute2 \
        procps \
        ca-certificates \
        curl \
        tar \
        gzip \
        less \
        nano \
        tzdata; \
    rm -rf /var/lib/apt/lists/* /etc/systemd/system/*.wants/*; \
    mkdir -p /run/sshd /etc/ssh/sshd_config.d; \
    printf '%s\n' \
        'PermitRootLogin yes' \
        'PasswordAuthentication yes' \
        'UsePAM yes' \
        'Port 22' \
        > /etc/ssh/sshd_config.d/99-miracle.conf; \
    ssh-keygen -A; \
    systemctl enable ssh.service; \
    systemctl set-default multi-user.target; \
    rm -f /etc/machine-id; \
    touch /etc/machine-id; \
    : > /etc/motd

EXPOSE 22
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
