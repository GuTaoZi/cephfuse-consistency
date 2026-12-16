FROM cephfuse-testbed/ceph:v19.2.7
LABEL org.cs7610.patch="client-fc-revoke + client-stale-lease: invalidate kernel page cache on Fc revoke, and drop cached file data when a session cap lease lapses or goes stale"
RUN mv /usr/bin/ceph-fuse /usr/bin/ceph-fuse.orig
# Patched ceph-fuse plus the libceph-common.so.2 built from the same tree (RPATH -> /usr/lib64/ceph-patched);
# the release libceph-common in /usr/lib64/ceph is left untouched for the daemons and ceph-fuse.orig.
COPY lib/libceph-common.so.2 /usr/lib64/ceph-patched/libceph-common.so.2
COPY ceph-fuse /usr/bin/ceph-fuse
COPY combined.diff /usr/share/doc/client-fc-revoke-stale-lease.diff
COPY stale-lease.diff /usr/share/doc/client-stale-lease.diff
