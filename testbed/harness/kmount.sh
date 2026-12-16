#!/bin/bash
# Usage (inside a client container): kmount.sh <logfile> [extra mount options]
# Mounts CephFS at /mnt/cephfs with the kernel client, the baseline for ceph-fuse.
# Needs the host's ceph module (sudo modprobe ceph) and a rootful runtime: rootless podman
# cannot mount a kernel filesystem. mount.ceph cannot drop capabilities inside a container,
# so this skips it (mount -i) and passes the mon address and the secret itself.
set -euo pipefail
log=$1; shift
name=$(hostname -s)
mkdir -p "$(dirname "$log")" /mnt/cephfs
mountpoint -q /mnt/cephfs && { echo "already mounted" >&2; exit 0; }
mon=$(awk -F'= *' '/^[[:space:]]*mon[ _]host/{print $2; exit}' /etc/ceph/ceph.conf | grep -oE '[0-9]+(\.[0-9]+){3}' | head -1)
key=$(awk '/key *=/{print $3; exit}' "/etc/ceph/ceph.client.$name.keyring")
[ -n "$mon" ] && [ -n "$key" ] || { echo "no mon address or key for client.$name" >&2; exit 1; }
opts="name=$name,secret=$key,mds_namespace=cephfs${1:+,$1}"
if mount -i -t ceph "$mon:6789:/" /mnt/cephfs -o "$opts" >"$log" 2>&1; then
  echo "kernel mount of $mon:6789:/ as client.$name on $(uname -r)" | tee -a "$log"
  exit 0
fi
echo "kernel mount failed (is the ceph module loaded on the host?)" >&2; cat "$log" >&2; exit 1
