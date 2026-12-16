# Multi-arch (amd64/arm64): quay.io/ceph/ceph publishes both. Pin the tag for reproducibility.
ARG CEPH_TAG=v19.2.7
FROM quay.io/ceph/ceph:${CEPH_TAG}
# tc/ip/iptables/ping for fault injection; fusermount; procps/psmisc for pid lookup.
# fuse3 on EL10-based images, fuse on EL9-based ones.
RUN dnf install -y --setopt=install_weak_deps=False \
        iproute iproute-tc iptables-nft iputils procps-ng psmisc util-linux \
    && (dnf install -y fuse3 || dnf install -y fuse) \
    && dnf clean all
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
