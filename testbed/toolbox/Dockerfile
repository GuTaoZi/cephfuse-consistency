# Toolbox: the testbed's host-side tools (tb, the harness, compose) in one image, so a user needs
# only Docker (or a Docker-compatible podman API). It drives the host daemon through its socket.
FROM docker:27-cli
RUN apk add --no-cache bash python3 coreutils grep sed gawk findutils procps util-linux
COPY entrypoint.sh /usr/local/bin/tbx-entry
ENV TB_TOOLBOX=1
ENTRYPOINT ["/usr/local/bin/tbx-entry"]
