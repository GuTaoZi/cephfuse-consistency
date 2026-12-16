#!/bin/bash
# Usage (inside a client container): mount.sh <logfile> [extra ceph-fuse args...]
# Mounts CephFS at /mnt/cephfs with ceph-fuse in the foreground (detached by the caller)
# so that the daemon is a separate process from the workload (kill -STOP-able).
set -euo pipefail
log=$1; shift
name=$(hostname -s)
mkdir -p "$(dirname "$log")" /mnt/cephfs
mountpoint -q /mnt/cephfs && { echo "already mounted" >&2; exit 0; }
setsid ceph-fuse -f -n "client.$name" --client_fs cephfs /mnt/cephfs \
    --log_to_file=true --log_file="$log" "$@" >"$log.stdout" 2>&1 < /dev/null &
for i in $(seq 1 60); do
  mountpoint -q /mnt/cephfs && { echo "mounted pid=$(pgrep -x ceph-fuse)"; exit 0; }
  sleep 0.5
done
echo "mount timed out" >&2; cat "$log.stdout" >&2; exit 1
