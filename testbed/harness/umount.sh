#!/bin/bash
# Tear down the ceph-fuse mount even if the daemon is hung or evicted.
pkill -CONT -x ceph-fuse 2>/dev/null || true
fusermount -u -z /mnt/cephfs 2>/dev/null || umount -l /mnt/cephfs 2>/dev/null || true
pkill -TERM -x ceph-fuse 2>/dev/null || true
for i in $(seq 1 20); do pgrep -x ceph-fuse >/dev/null || exit 0; sleep 0.5; done
pkill -KILL -x ceph-fuse 2>/dev/null || true
umount -l /mnt/cephfs 2>/dev/null || true
