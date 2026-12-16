FROM cephfuse-testbed/ceph:v19.2.7
LABEL org.cs7610.patch="consistency-monitor"
RUN mv /usr/bin/ceph-fuse /usr/bin/ceph-fuse.orig
COPY lib/libceph-common.so.2 /usr/lib64/ceph-patched/libceph-common.so.2
COPY ceph-fuse /usr/bin/ceph-fuse
