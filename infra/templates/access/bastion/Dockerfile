# Local self-test stand-in for the bastion VM (the real bastion is VM 900002, see ws-access-ops.md).
FROM alpine:3.22
RUN apk add --no-cache openssh-server coreutils \
 # mirror the Debian bastion paths the platform calls (/usr/bin/{chmod,mv,stat,sha256sum})
 && for b in chmod mv stat; do ln -sf ../../bin/coreutils /usr/bin/$b; done \
 && adduser -D -s /sbin/nologin cr && sed -i 's/^cr:!/cr:*/' /etc/shadow \
 && adduser -D -H -s /sbin/nologin cr-keys \
 && mkdir -p /etc/cr-bastion/keys.d && chmod 0755 /etc/cr-bastion /etc/cr-bastion/keys.d && rm -f /etc/ssh/ssh_host_* && ssh-keygen -q -t ed25519 -N "" -f /etc/ssh/ssh_host_ed25519_key
COPY sshd_config /etc/ssh/sshd_config
COPY cr-bastion-keys /usr/local/sbin/cr-bastion-keys
RUN chown root:root /usr/local/sbin/cr-bastion-keys && chmod 0755 /usr/local/sbin/cr-bastion-keys
RUN sed -i 's/^ListenAddress .*/ListenAddress 0.0.0.0/' /etc/ssh/sshd_config && mkdir -p /run/sshd
CMD ["/usr/sbin/sshd", "-D", "-e"]
