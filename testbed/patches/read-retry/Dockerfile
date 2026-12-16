FROM cephfuse-testbed/ceph:v19.2.7
LABEL org.cs7610.patch="client-readfix: blocking _read keeps the bytes of a short sync read when it retries after re-verifying the size"
RUN mv /usr/bin/ceph-fuse /usr/bin/ceph-fuse.orig
# Patched ceph-fuse plus the libceph-common.so.2 built from the same tree (RPATH -> /usr/lib64/ceph-patched);
# the release libceph-common in /usr/lib64/ceph is left untouched for the daemons and ceph-fuse.orig.
COPY lib/libceph-common.so.2 /usr/lib64/ceph-patched/libceph-common.so.2
COPY ceph-fuse /usr/bin/ceph-fuse
COPY readfix.diff /usr/share/doc/client-readfix.diff
