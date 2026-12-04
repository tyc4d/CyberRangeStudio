# cr-jump: the student's landing box inside a training lab. Must be preloaded into worker
# template 900000 as the image named by CR_PVE_ACCESS_JUMP_IMAGE (default cr-jump:1);
# workers run `compose up --pull never` and have no internet.
FROM alpine:3.22
RUN apk add --no-cache openssh-server bash curl nmap nmap-ncat python3 socat bind-tools \
 && adduser -D -s /bin/bash student \
 && sed -i 's/^student:!/student:*/' /etc/shadow \
 && mkdir -p /etc/cr-jump && chmod 0755 /etc/cr-jump \
 && rm -f /etc/ssh/ssh_host_*
COPY sshd_config /etc/ssh/sshd_config
COPY entrypoint.sh /usr/local/sbin/cr-jump-entrypoint
RUN chmod 0644 /etc/ssh/sshd_config && chmod 0755 /usr/local/sbin/cr-jump-entrypoint
EXPOSE 22
ENTRYPOINT ["/usr/local/sbin/cr-jump-entrypoint"]
