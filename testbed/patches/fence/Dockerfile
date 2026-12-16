# cephfuse-testbed/ceph:v19.2.7-fence: the release image with a patched ceph-osd and ceph-fuse.
# Context: ceph-osd, ceph-fuse (RPATH /usr/lib64/ceph-patched, set with patchelf), lib/libceph-common.so.2
# from the same tree, and the two diffs.
FROM cephfuse-testbed/ceph:v19.2.7
LABEL org.cs7610.patch="fence: OSD refuses requests sent before their sender was blocklisted; ceph-fuse checks every epoch of a map message for its own blocklisting"
RUN mv /usr/bin/ceph-fuse /usr/bin/ceph-fuse.orig && mv /usr/bin/ceph-osd /usr/bin/ceph-osd.orig
COPY lib/libceph-common.so.2 /usr/lib64/ceph-patched/libceph-common.so.2
COPY ceph-osd /usr/bin/ceph-osd
COPY ceph-fuse /usr/bin/ceph-fuse
COPY osd-fence.diff client-fence.diff /usr/share/doc/
