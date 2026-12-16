#!/bin/bash
cd "$(dirname "$0")/../.."
export TB_PROJECT=cephfuse-rr TB_NET=172.30.7 CEPH_TAG=${1:-v19.2.7}
SECS=${2:-40}
bash tb umount all
bash tb mount client1
bash tb mount client2 --fuse_disable_pagecache=true
F=/mnt/cephfs/rr-repro-$(date +%s).dat
bash tb exec client2 python3 /runs/rr/repro.py read $F $SECS > /tmp/rr-repro-read.log 2>&1 &
sleep 1
bash tb exec client1 python3 /runs/rr/repro.py write $F $SECS
wait
cat /tmp/rr-repro-read.log
