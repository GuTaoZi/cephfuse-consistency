FROM cephfuse-testbed/ceph:v19.2.7
LABEL org.cs7610.patch="client-fc-revoke: invalidate kernel page cache on Fc revoke even if ObjectCacher is empty"
RUN mv /usr/bin/ceph-fuse /usr/bin/ceph-fuse.orig
# Patched ceph-fuse plus the libceph-common.so.2 built from the same tree (RPATH -> /usr/lib64/ceph-patched);
# the release libceph-common in /usr/lib64/ceph is left untouched for the daemons and ceph-fuse.orig.
COPY lib/libceph-common.so.2 /usr/lib64/ceph-patched/libceph-common.so.2
COPY ceph-fuse /usr/bin/ceph-fuse
COPY client-fc-revoke.diff /usr/share/doc/client-fc-revoke.diff
