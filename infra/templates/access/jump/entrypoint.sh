#!/bin/sh
# Fresh host key per lab instance (never baked into the shared template image).
set -eu
[ -f /etc/ssh/ssh_host_ed25519_key ] || ssh-keygen -q -t ed25519 -N "" -f /etc/ssh/ssh_host_ed25519_key
mkdir -p /run/sshd /var/empty
exec /usr/sbin/sshd -D -e
