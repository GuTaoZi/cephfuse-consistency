#!/bin/bash
# Role-based entrypoint for a minimal CephFS cluster in containers (no cephadm).
#   ROLE=mon|mgr|osd|mds|client   (required)
#   NAME=<daemon id>              (mgr/mds/client; OSD ids are allocated by the mon)
# /etc/ceph is a volume shared by every container. The mon writes ceph.conf and the
# admin keyring there on first boot; everyone else waits for them.
set -euo pipefail

ROLE=${ROLE:?ROLE must be set}
NAME=${NAME:-$(hostname -s)}
TB_NET=${TB_NET:-172.30.0}
MON_IP=${MON_IP:-$TB_NET.10}
CONF=/etc/ceph/ceph.conf
ADMIN_KEYRING=/etc/ceph/ceph.client.admin.keyring

log() { echo "[$(date +%T)] [$ROLE/$NAME] $*" >&2; }

wait_for_mon() {
  until [ -s "$CONF" ] && [ -s "$ADMIN_KEYRING" ]; do sleep 1; done
  until timeout 10 ceph -s >/dev/null 2>&1; do log "waiting for mon"; sleep 2; done
}

bootstrap_mon() {
  local data=/var/lib/ceph/mon/ceph-mon
  if [ -e "$data/done" ]; then return; fi
  log "bootstrapping new cluster on $TB_NET.0/24"
  local fsid; fsid=$(uuidgen)
  cat >"$CONF" <<EOF
[global]
fsid = $fsid
mon_initial_members = mon
mon_host = $MON_IP
public_network = $TB_NET.0/24
osd_pool_default_size = ${TB_POOL_SIZE:-3}
osd_pool_default_min_size = ${TB_POOL_MIN_SIZE:-2}
osd_pool_default_pg_autoscale_mode = off
mon_allow_pool_size_one = true
mon_allow_pool_delete = true
mon_warn_on_pool_no_redundancy = false
mon_warn_on_insecure_global_id_reclaim_allowed = false
mon_max_pg_per_osd = 1000
osd_crush_chooseleaf_type = 0
log_to_file = false
log_to_stderr = true
err_to_stderr = true

[osd]
osd_objectstore = bluestore
bluestore_block_create = true
bluestore_block_size = ${TB_OSD_BLOCK_SIZE:-10737418240}
osd_memory_target = ${TB_OSD_MEMORY_TARGET:-1073741824}

[mds]
mds_cache_memory_limit = 536870912

[client]
# ceph-fuse otherwise remounts to trim dentries and aborts on failure in containers (tracker #62664)
client_try_dentry_invalidate = true
log_to_stderr = false
EOF
  ceph-authtool --create-keyring /tmp/mon.keyring --gen-key -n mon. --cap mon 'allow *'
  ceph-authtool --create-keyring "$ADMIN_KEYRING" --gen-key -n client.admin \
    --cap mon 'allow *' --cap osd 'allow *' --cap mds 'allow *' --cap mgr 'allow *'
  ceph-authtool /tmp/mon.keyring --import-keyring "$ADMIN_KEYRING"
  monmaptool --create --addv mon "[v2:$MON_IP:3300,v1:$MON_IP:6789]" --fsid "$fsid" /tmp/monmap
  mkdir -p "$data"
  ceph-mon --mkfs -i mon --monmap /tmp/monmap --keyring /tmp/mon.keyring
  touch "$data/done"
}

case "$ROLE" in
  mon)
    bootstrap_mon
    exec ceph-mon -f -i mon --public-addr "$MON_IP"
    ;;

  mgr)
    wait_for_mon
    d=/var/lib/ceph/mgr/ceph-$NAME; mkdir -p "$d"
    ceph auth get-or-create "mgr.$NAME" mon 'allow profile mgr' osd 'allow *' mds 'allow *' -o "$d/keyring"
    exec ceph-mgr -f -i "$NAME"
    ;;

  osd)
    wait_for_mon
    existing=$(ls -d /var/lib/ceph/osd/ceph-* 2>/dev/null | head -1 || true)
    if [ -n "$existing" ] && [ -s "$existing/whoami" ]; then
      id=$(cat "$existing/whoami")
    else
      uuid=$(uuidgen)
      # OSD_ID pins container osdN to osd.N; without it the mon allocates the next free id.
      id=$(ceph osd new "$uuid" ${OSD_ID:+"$OSD_ID"})
      d=/var/lib/ceph/osd/ceph-$id; mkdir -p "$d"
      ceph auth get-or-create "osd.$id" mon 'allow profile osd' mgr 'allow profile osd' osd 'allow *' -o "$d/keyring"
      ceph-osd -i "$id" --mkfs --osd-uuid "$uuid" --osd-data "$d" --keyring "$d/keyring"
      log "created osd.$id"
    fi
    exec ceph-osd -f -i "$id"
    ;;

  mds)
    wait_for_mon
    d=/var/lib/ceph/mds/ceph-$NAME; mkdir -p "$d"
    ceph auth get-or-create "mds.$NAME" mon 'allow profile mds' osd 'allow rwx' mds 'allow' mgr 'allow profile mds' -o "$d/keyring"
    if ! ceph fs ls 2>/dev/null | grep -q 'name: cephfs'; then
      ceph osd pool create cephfs_metadata 16 >/dev/null || true
      ceph osd pool create cephfs_data 32 >/dev/null || true
      ceph fs new cephfs cephfs_metadata cephfs_data 2>/dev/null || true
    fi
    if [ "${TB_STANDBY_REPLAY:-false}" = "true" ]; then
      ceph fs set cephfs allow_standby_replay true >/dev/null 2>&1 || true
    fi
    exec ceph-mds -f -i "$NAME"
    ;;

  client)
    # The harness and `tb mount` mount ceph-fuse on demand (harness/mount.sh), so each
    # trial starts with a new session and empty kernel caches. Only create the key here.
    wait_for_mon
    until ceph fs ls 2>/dev/null | grep -q 'name: cephfs'; do sleep 2; done
    kr=/etc/ceph/ceph.client.$NAME.keyring
    [ -s "$kr" ] || ceph fs authorize cephfs "client.$NAME" / rw >"$kr"
    mkdir -p /mnt/cephfs
    log "ready"
    exec sleep infinity
    ;;

  *) echo "unknown ROLE=$ROLE" >&2; exit 1 ;;
esac
