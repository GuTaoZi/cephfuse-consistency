#!/bin/bash
docker exec q5-builder bash -c "cd /build/ceph && rm -rf build && \
 ./do_cmake.sh -DWITH_TESTS=OFF -DWITH_MANPAGE=OFF -DWITH_RADOSGW=OFF -DWITH_RBD=OFF -DWITH_KRBD=OFF -DWITH_SPDK=OFF -DWITH_SEASTAR=OFF \
   -DWITH_MGR_DASHBOARD_FRONTEND=OFF -DWITH_FMT_HEADER_ONLY=ON -DCMAKE_BUILD_TYPE=RelWithDebInfo -DBOOST_J=24 \
   -DCMAKE_INSTALL_PREFIX=/usr -DCMAKE_INSTALL_LIBDIR=lib64 && echo CONFIGURE_DONE && \
 time cmake --build build --target ceph-fuse -j24 && echo BUILD_DONE || echo BUILD_FAILED"
