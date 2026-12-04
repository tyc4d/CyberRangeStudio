#!/usr/bin/env bash
# Local (Docker-only, no PVE) check of the access-layer SSH policy with the real sshd configs and
# the platform's real authorized_keys renderers.
#   usage: infra/templates/access/selftest.sh <fresh-output-dir>
# Containers/network use fixed names prefixed cr-acc-selftest and are removed at the end.
set -uo pipefail
OUT="${1:?output dir}"
[ -e "$OUT" ] && { echo "refusing: $OUT exists (use a fresh dir)"; exit 2; }
mkdir -p "$OUT" && chmod 700 "$OUT"
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
PY="${PY:-/home/tyc4d/cr-project/.venv/bin/python}"
NET=cr-acc-selftest
SUBNET=10.199.0.0/24 BASTION_IP=10.199.0.2 WORKER_IP=10.199.0.3 JUMP_IP=10.199.0.4
cleanup() { docker rm -f cr-acc-selftest-bastion cr-acc-selftest-worker cr-acc-selftest-jump >/dev/null 2>&1
            docker network rm "$NET" >/dev/null 2>&1; }
trap cleanup EXIT
cleanup
docker build -q -t cr-jump:selftest "$ROOT/infra/templates/access/jump" >/dev/null
docker build -q -t cr-bastion:selftest "$ROOT/infra/templates/access/bastion" >/dev/null

cd "$ROOT/apps/api"
OUT="$OUT" WORKER_IP="$WORKER_IP" PYTHONPATH=. "$PY" - <<'EOF'
import os
from pathlib import Path
from app.deploy.backends import pve_access as a
out, ip = Path(os.environ["OUT"]), os.environ["WORKER_IP"]
good, other = a.generate_student_key("cr-lab-900101"), a.generate_student_key("cr-lab-900102")
for name, key in (("student", good), ("other", other)):
    (out / name).write_text(key.private_key); (out / name).chmod(0o600)
lease = {"vmid": 900101, "ip": ip, "public_key": good.public_key, "expires_at": "2099-01-01T00:00:00+00:00", "state": "active"}
import shlex
A, B = "a" * 32, "b" * 32                     # two API instances sharing the bastion
for owner in (A, B):                           # the backend's exact install sequence, one command per line
    (out / f"install_{owner}.sh").write_text("".join(shlex.join(c) + "\n" for c in a.bastion_install_commands(owner)))
(out / "jump_keys").write_text(a.render_jump_authorized_keys(good.public_key, lease["expires_at"], 900101))
for name, leases in (("keys", [lease]), ("keys_bug", [lease]), ("keys_revoked", [{**lease, "state": "revoke_pending"}]),
                     ("keys_expired", [{**lease, "expires_at": "2020-01-01T00:00:00+00:00"}])):
    d = out / name; d.mkdir(); (d / f"{A}.keys").write_text(a.render_bastion_authorized_keys(leases, A))
    # instance B's student ("other") is keyed only for B's own lab address, never for A's lab
    (d / f"{B}.keys").write_text(a.render_bastion_authorized_keys(
        [{"vmid": 900150, "ip": "10.199.0.50", "public_key": other.public_key,
          "expires_at": "2099-01-01T00:00:00+00:00", "state": "active"}], B))
EOF
chmod 644 "$OUT"/jump_keys

docker network create --subnet "$SUBNET" "$NET" >/dev/null
docker run -d --name cr-acc-selftest-jump --network "$NET" --ip "$JUMP_IP" \
  --cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add SYS_CHROOT \
  --cap-add AUDIT_WRITE --cap-add NET_BIND_SERVICE --security-opt no-new-privileges:true \
  --sysctl net.ipv4.ip_forward=0 --pids-limit 256 \
  -v "$OUT/jump_keys:/etc/cr-jump/authorized_keys:ro" cr-jump:selftest >/dev/null
docker run -d --name cr-acc-selftest-worker --network "$NET" --ip "$WORKER_IP" --entrypoint socat \
  cr-jump:selftest TCP-LISTEN:2222,fork,reuseaddr "TCP:$JUMP_IP:22" >/dev/null
docker run -d --name cr-acc-selftest-bastion --network "$NET" --ip "$BASTION_IP" cr-bastion:selftest >/dev/null
# Install key files exactly as the platform does: QGA file-write leaves root 0600 (umask 077 here),
# then the backend's own command list (chmod 0644 staging, mv into place). No manual chmod.
install_keys() { # install_keys <dir> [skip-install-commands]
  local f owner
  for f in "$1"/*.keys; do
    owner=$(basename "$f" .keys)
    docker exec -i cr-acc-selftest-bastion sh -c "umask 077; cat > /etc/cr-bastion/keys.d/$owner.keys.new" < "$f"
    if [ -z "${2:-}" ]; then
      while IFS= read -r line; do eval "docker exec cr-acc-selftest-bastion $line"; done < "$OUT/install_$owner.sh"
    else # the R2-1 bug: rename without the chmod (file stays 0600)
      docker exec cr-acc-selftest-bastion /usr/bin/mv -f "/etc/cr-bastion/keys.d/$owner.keys.new" "/etc/cr-bastion/keys.d/$owner.keys"
    fi
  done
}
install_keys "$OUT/keys_bug" skip   # first, prove the test sees the real mode
sleep 3

O=(-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=8 -o IdentitiesOnly=yes)
via() { # via <key> <dest> <port> <cmd...>
  local key=$1 dest=$2 port=$3; shift 3
  ssh "${O[@]}" -i "$OUT/$key" -o "ProxyCommand=ssh ${O[*]} -i $OUT/$key -W %h:%p cr@$BASTION_IP" -p "$port" "student@$dest" "$@"
}
pass=0 fail=0
check() { local name=$1 expect=$2; shift 2; local got; got=$("$@" 2>&1); local rc=$?
  if { [ "$expect" = ok ] && [ $rc -eq 0 ]; } || { [ "$expect" = denied ] && [ $rc -ne 0 ]; }; then
    echo "PASS  $name"; pass=$((pass+1)); else echo "FAIL  $name (rc=$rc) ${got:0:200}"; fail=$((fail+1)); fi
  printf '%s\n' "--- $name rc=$rc" "$got" >> "$OUT/transcript.txt"; }

check "key file left 0600 by QGA (no chmod) => sshd cannot read it, login refused" denied \
  via student "$WORKER_IP" 2222 true
install_keys "$OUT/keys"
check "installed key file is 0644 root:root (backend readback form)" ok \
  bash -c "docker exec cr-acc-selftest-bastion /usr/bin/stat -c '%a %U:%G' /etc/cr-bastion/keys.d/$(printf 'a%.0s' {1..32}).keys | grep -qx '644 root:root'"
t_whoami()   { via student "$WORKER_IP" 2222 id -un | grep -qx student; }
t_caps()     { via student "$WORKER_IP" 2222 'grep CapEff /proc/self/status' | grep -q 0000000000000000; }
t_shell()    { ssh "${O[@]}" -tt -i "$OUT/student" "cr@$BASTION_IP" id 2>&1 | grep -q uid=; }
t_jumpfwd()  { ssh "${O[@]}" -i "$OUT/student" -o "ProxyCommand=ssh ${O[*]} -i $OUT/student -W %h:%p cr@$BASTION_IP" \
                 -p 2222 -W "$BASTION_IP:22" "student@$WORKER_IP" </dev/null 2>/dev/null | head -c 4 | grep -q SSH; }
check "student reaches own jump box via bastion (whoami=student)" ok t_whoami
check "jump: student shell has zero effective capabilities" ok t_caps
check "bastion: no shell for the student key (even with forced TTY)" denied t_shell
check "bastion: forward to another destination (bastion:22) refused" denied \
  ssh "${O[@]}" -i "$OUT/student" -W "$BASTION_IP:22" "cr@$BASTION_IP"
check "bastion: forward to jump container directly (:22, bypassing worker) refused" denied \
  ssh "${O[@]}" -i "$OUT/student" -W "$JUMP_IP:22" "cr@$BASTION_IP"
check "bastion: remote forward (-R) refused" denied \
  timeout 15 ssh "${O[@]}" -i "$OUT/student" -o ExitOnForwardFailure=yes -N -R 9000:127.0.0.1:22 "cr@$BASTION_IP"
check "jump: TCP forwarding from the jump box (-W) refused" denied t_jumpfwd
check "another instance's student key cannot open this lab (permitopen is per lab)" denied \
  via other "$WORKER_IP" 2222 true
check "bastion lists the union of all instance key files" ok \
  bash -c "docker exec cr-acc-selftest-bastion /usr/local/sbin/cr-bastion-keys cr | grep -c permitopen | grep -qx 2"
check "root login on jump refused" denied \
  ssh "${O[@]}" -i "$OUT/student" -o "ProxyCommand=ssh ${O[*]} -i $OUT/student -W %h:%p cr@$BASTION_IP" -p 2222 "root@$WORKER_IP" true

install_keys "$OUT/keys_expired"
check "expired lease refused at bastion" denied via student "$WORKER_IP" 2222 true
install_keys "$OUT/keys_revoked"
check "revoked lease (teardown) refused at bastion" denied via student "$WORKER_IP" 2222 true

echo "passed=$pass failed=$fail (transcript: $OUT/transcript.txt)"
[ "$fail" -eq 0 ]
