| trial | arm | s | content reads | phantom | misplaced | other | misplaced/min | by reader/path |
|---|---|---|---|---|---|---|---|---|
| ctl-min-dpc-20261111-231948 | v19.2.7 ceph-fuse no-pagecache | 60 | 1301 | 0 | 0 | 0 | 0.0 | - |
| ctl-pc-20261111-235947 | v19.2.7 ceph-fuse pagecache | 60 | 3843 | 89 | 7 | 82 | 7.0 | client2/fd 1, client2/reopen 2, client3/fd 3, client3/reopen 1 |
| ctl2-min-dpc-20261111-232739 | v19.2.7 ceph-fuse no-pagecache | 60 | 3326 | 12 | 12 | 0 | 12.0 | client2/fd 3, client2/reopen 3, client3/fd 3, client3/reopen 3 |
| ctl2-min-dpc-20261111-233205 | v19.2.7 ceph-fuse no-pagecache | 60 | 3465 | 12 | 12 | 0 | 12.0 | client2/fd 2, client2/reopen 3, client3/fd 3, client3/reopen 4 |
| ctl2-min-dpc-20261111-233630 | v19.2.7 ceph-fuse no-pagecache | 60 | 3647 | 38 | 38 | 0 | 38.0 | client2/fd 11, client2/reopen 9, client3/fd 10, client3/reopen 8 |
| ctl3-fresh-dpc-20261111-235824 | v19.2.7 ceph-fuse no-pagecache | 60 | 3950 | 31 | 31 | 0 | 31.0 | client2/fd 9, client2/reopen 7, client3/fd 12, client3/reopen 3 |
| fix-min-dpc-20261111-231724 | v19.2.7-readfix ceph-fuse no-pagecache | 60 | 3566 | 0 | 0 | 0 | 0.0 | - |
| fix-min-dpc-20261111-232208 | v19.2.7-readfix ceph-fuse no-pagecache | 60 | 3428 | 0 | 0 | 0 | 0.0 | - |
| fix-pc-20261111-235546 | v19.2.7-readfix ceph-fuse pagecache | 60 | 3808 | 87 | 0 | 87 | 0.0 | - |
| fix2-debug20-20261111-233843 | v19.2.7-readfix ceph-fuse no-pagecache | 30 | 1808 | 0 | 0 | 0 | 0.0 | - |
| fix2-min-dpc-20261111-232456 | v19.2.7-readfix ceph-fuse no-pagecache | 60 | 3644 | 0 | 0 | 0 | 0.0 | - |
| fix2-min-dpc-20261111-232952 | v19.2.7-readfix ceph-fuse no-pagecache | 60 | 3395 | 0 | 0 | 0 | 0.0 | - |
| fix2-min-dpc-20261111-233418 | v19.2.7-readfix ceph-fuse no-pagecache | 60 | 3498 | 0 | 0 | 0 | 0.0 | - |
| fix3-fresh-dpc-20261111-235311 | v19.2.7-readfix ceph-fuse no-pagecache | 60 | 3998 | 0 | 0 | 0 | 0.0 | - |
| v19-1r-fd-dpc-20261111-231005 | v19.2.7 ceph-fuse no-pagecache | 60 | 876 | 2 | 2 | 0 | 2.0 | client2/fd 2 |
| v19-debug20-20261111-231541 | v19.2.7 ceph-fuse no-pagecache | 30 | 1842 | 13 | 13 | 0 | 26.0 | client2/fd 6, client3/fd 7 |
| v19-kclient-20261111-231157 | v19.2.7 kernel client (client2,client3) | 60 | 3324 | 0 | 0 | 0 | 0.0 | - |
| v19-kclient-20261111-231349 | v19.2.7 kernel client (client2,client3) | 60 | 3369 | 0 | 0 | 0 | 0.0 | - |
| v19-min-dpc-20261111-230125 | v19.2.7 ceph-fuse no-pagecache | 60 | 3761 | 63 | 63 | 0 | 62.9 | client2/fd 23, client2/reopen 10, client3/fd 20, client3/reopen 10 |
| v19-min-dpc-20261111-230617 | v19.2.7 ceph-fuse no-pagecache | 60 | 3963 | 70 | 70 | 0 | 69.9 | client2/fd 23, client2/reopen 15, client3/fd 22, client3/reopen 10 |
| v19-min-dpc-20261111-230812 | v19.2.7 ceph-fuse no-pagecache | 60 | 3451 | 4 | 4 | 0 | 4.0 | client2/fd 2, client3/fd 2 |
| v20-min-dpc-20261111-234016 | v20.2.5 ceph-fuse no-pagecache | 60 | 4130 | 90 | 90 | 0 | 89.9 | client2/fd 12, client2/reopen 34, client3/fd 10, client3/reopen 34 |
| v20-min-dpc-20261111-234139 | v20.2.5 ceph-fuse no-pagecache | 60 | 4110 | 93 | 93 | 0 | 92.9 | client2/fd 12, client2/reopen 36, client3/fd 14, client3/reopen 31 |
| v21-min-dpc-20261111-234747 | v21.2.0 ceph-fuse no-pagecache | 60 | 4115 | 83 | 83 | 0 | 82.9 | client2/fd 5, client2/reopen 37, client3/fd 2, client3/reopen 39 |
| v21-min-dpc-20261111-234910 | v21.2.0 ceph-fuse no-pagecache | 60 | 4183 | 87 | 87 | 0 | 86.9 | client2/fd 13, client2/reopen 33, client3/fd 4, client3/reopen 37 |

| group | arm | trials | content reads | misplaced (per trial) | other phantom | misplaced/min | % of reads |
|---|---|---|---|---|---|---|---|
| ctl-min-dpc | v19.2.7 ceph-fuse no-pagecache | 1 | 1301 | 0 (0) | 0 | 0.0 | 0.00 |
| ctl-pc | v19.2.7 ceph-fuse pagecache | 1 | 3843 | 7 (7) | 82 | 7.0 | 0.18 |
| ctl2-min-dpc | v19.2.7 ceph-fuse no-pagecache | 3 | 10438 | 62 (12, 12, 38) | 0 | 20.6 | 0.59 |
| ctl3-fresh-dpc | v19.2.7 ceph-fuse no-pagecache | 1 | 3950 | 31 (31) | 0 | 31.0 | 0.78 |
| fix-min-dpc | v19.2.7-readfix ceph-fuse no-pagecache | 2 | 6994 | 0 (0, 0) | 0 | 0.0 | 0.00 |
| fix-pc | v19.2.7-readfix ceph-fuse pagecache | 1 | 3808 | 0 (0) | 87 | 0.0 | 0.00 |
| fix2-debug20 | v19.2.7-readfix ceph-fuse no-pagecache | 1 | 1808 | 0 (0) | 0 | 0.0 | 0.00 |
| fix2-min-dpc | v19.2.7-readfix ceph-fuse no-pagecache | 3 | 10537 | 0 (0, 0, 0) | 0 | 0.0 | 0.00 |
| fix3-fresh-dpc | v19.2.7-readfix ceph-fuse no-pagecache | 1 | 3998 | 0 (0) | 0 | 0.0 | 0.00 |
| v19-1r-fd-dpc | v19.2.7 ceph-fuse no-pagecache | 1 | 876 | 2 (2) | 0 | 2.0 | 0.23 |
| v19-debug20 | v19.2.7 ceph-fuse no-pagecache | 1 | 1842 | 13 (13) | 0 | 26.0 | 0.71 |
| v19-kclient | v19.2.7 kernel client (client2,client3) | 2 | 6693 | 0 (0, 0) | 0 | 0.0 | 0.00 |
| v19-min-dpc | v19.2.7 ceph-fuse no-pagecache | 3 | 11175 | 137 (63, 70, 4) | 0 | 45.6 | 1.23 |
| v20-min-dpc | v20.2.5 ceph-fuse no-pagecache | 2 | 8240 | 183 (90, 93) | 0 | 91.4 | 2.22 |
| v21-min-dpc | v21.2.0 ceph-fuse no-pagecache | 2 | 8298 | 170 (83, 87) | 0 | 84.9 | 2.05 |
