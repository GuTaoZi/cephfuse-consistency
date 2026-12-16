"""Testbed configuration shared with ./tb: reads ../.env, letting the environment override it."""
import os

_TB_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ENV_FILE = os.path.join(_TB_DIR, ".env")
# Host directory for trial output, bind-mounted at /runs in the clients (same rule as ./tb).
RUNS = os.path.join(_TB_DIR, os.environ.get("TB_RUNS_DIR") or "runs")


def _load():
    cfg = {}
    if os.path.exists(_ENV_FILE):
        with open(_ENV_FILE) as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if "=" in line:
                    k, v = line.split("=", 1)
                    cfg[k.strip()] = v.strip()
    for k in list(cfg) + ["CEPH_TAG", "TB_PROJECT", "TB_NET"]:
        if k in os.environ:
            cfg[k] = os.environ[k]
    return cfg


CFG = _load()
PROJECT = CFG.get("TB_PROJECT", "cephfuse")
NET = CFG.get("TB_NET", "172.30.0")
CEPH_TAG = CFG.get("CEPH_TAG", "v19.2.7")

OSDS = ["osd0", "osd1", "osd2"]
MDSS = ["mds-a", "mds-b"]
CLIENTS = ["client1", "client2", "client3"]
SERVERS = ["mon", "mgr"] + OSDS + MDSS

_HOST = {"mon": 10, "mgr": 11, "osd0": 20, "osd1": 21, "osd2": 22,
         "mds-a": 30, "mds-b": 31, "client1": 101, "client2": 102, "client3": 103}


def ip(service):
    return "%s.%d" % (NET, _HOST[service])


# Peer sets for partition / netem scopes.
SCOPES = {
    "all": ["%s.0/24" % NET],
    "mon": [ip("mon")],
    "mgr": [ip("mgr")],
    "osd": [ip(s) for s in OSDS],
    "mds": [ip(s) for s in MDSS],
}
