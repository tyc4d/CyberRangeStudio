# Local self-test stand-in for the bastion VM (the real bastion is VM 900002, see ws-access-ops.md).
FROM alpine:3.22
RUN apk add --no-cache openssh-server \
 && adduser -D -s /sbin/nologin cr && sed -i 's/^cr:!/cr:*/' /etc/shadow \
 && mkdir -p /etc/cr-bastion && rm -f /etc/ssh/ssh_host_* && ssh-keygen -q -t ed25519 -N "" -f /etc/ssh/ssh_host_ed25519_key
COPY sshd_config /etc/ssh/sshd_config
RUN sed -i 's/^ListenAddress .*/ListenAddress 0.0.0.0/' /etc/ssh/sshd_config && mkdir -p /run/sshd
CMD ["/usr/sbin/sshd", "-D", "-e"]
