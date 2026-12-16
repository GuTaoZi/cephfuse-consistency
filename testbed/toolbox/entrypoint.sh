#!/bin/bash
# Toolbox entrypoint: give each user their own cluster, subnet and runs/ folder, then run the command.
#   up | status | trial ... | mount ... | fault ... | down | destroy --yes | ...   -> tb <command>
#   props <trial dirs>   check <trial dir>   zombie [args]   test   env   shell [cmd]
set -uo pipefail
die() { echo "tbx: $*" >&2; exit 1; }
[ -n "${TB_WORKDIR:-}" ] && cd "$TB_WORKDIR" 2>/dev/null || die "TB_WORKDIR is not mounted (run from testbed/ with compose.toolbox.yaml)"
{ [ -f compose.yaml ] && [ -f tb ]; } || die "run this from the testbed/ directory (compose.yaml, tb)"
umask 002

# Empty overrides from compose must not hide testbed/.env from tb (tb only reads unset variables).
for v in TB_PROJECT TB_NET CEPH_TAG; do [ -n "${!v:-}" ] || unset "$v"; done

user=$(printf '%s' "${TB_USER:-user}" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9' '-')
export TB_PROJECT=${TB_PROJECT:-cephfuse-$user}
export TB_RUNS_DIR=${TB_RUNS_DIR:-$TB_WORKDIR/runs/$user}
mkdir -p "$TB_RUNS_DIR"
saved=$TB_RUNS_DIR/.tbnet-$TB_PROJECT

# The subnet must stay the same for a project: the mon's address is stored in its data volume.
# Reuse the saved one; otherwise pick the first /24 from a per-user start that no network uses.
if [ -z "${TB_NET:-}" ] && [ -f "$saved" ]; then TB_NET=$(cat "$saved"); fi
if [ -z "${TB_NET:-}" ]; then
  # shellcheck disable=SC2046
  TB_NET=$(docker network inspect -f '{{.Name}} {{range .IPAM.Config}}{{.Subnet}} {{end}}' $(docker network ls -q) 2>/dev/null |
    python3 -c '
import ipaddress, sys, zlib
user, mine = sys.argv[1], sys.argv[2] + "_cephnet"
used = []
for line in sys.stdin:
    f = line.split()
    if f and f[0] != mine:
        used += [ipaddress.ip_network(x, strict=False) for x in f[1:] if ":" not in x]
start = 32 + zlib.crc32(user.encode()) % 200
for i in range(200):
    cand = "172.30.%d" % (32 + (start - 32 + i) % 200)
    n = ipaddress.ip_network(cand + ".0/24")
    if not any(n.overlaps(u) for u in used):
        print(cand); break' "$user" "$TB_PROJECT")
  [ -n "$TB_NET" ] || die "no free 172.30.x.0/24 subnet; set TB_NET"
fi
export TB_NET
echo "$TB_NET" >"$saved"

fix_owner() {   # files written here are root's; give them to the checkout's owner, group-writable
  local own; own=$(stat -c %u:%g "$TB_WORKDIR")
  chown -R "$own" "$TB_RUNS_DIR" 2>/dev/null; chmod -R g+rwX "$TB_RUNS_DIR" 2>/dev/null
  case $TB_RUNS_DIR in "$TB_WORKDIR"/runs/*) chown "$own" "$TB_WORKDIR/runs" 2>/dev/null ;; esac
  find harness -name __pycache__ -exec chown -R "$own" {} + 2>/dev/null
}
trap fix_owner EXIT

cmd=${1:-help}; [ $# -gt 0 ] && shift
case $cmd in
  env)    echo "TB_PROJECT=$TB_PROJECT TB_NET=$TB_NET TB_RUNS_DIR=$TB_RUNS_DIR CEPH_TAG=${CEPH_TAG:-default}" ;;
  props)  python3 harness/props.py "$@" ;;
  check)  python3 harness/check.py "$@" ;;
  zombie) python3 harness/zombie.py "$@" ;;
  test)   python3 harness/test_props.py ;;
  shell)  if [ $# -gt 0 ]; then bash -c "$*"; else bash; fi ;;
  *)      bash tb "$cmd" "$@" ;;
esac
