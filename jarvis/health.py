"""Cheap health checks surfaced at session start (design §4.3). Each returns a short
warning or nothing; none may be slow or raise."""
import json
import os
import time

from . import config

BACKUP_MAX_AGE = 2 * 86400
QUEUE_MAX_AGE = 3600  # a session waiting this long to be mined means the miner is stuck


def _backup(cfg):
    stamp = os.path.join(config.home(), "backups", "last-ok")
    if not os.path.exists(stamp):
        return "no successful backup yet"
    if time.time() - os.path.getmtime(stamp) > BACKUP_MAX_AGE:
        return "last backup is more than 2 days old"
    return None


def _miner(cfg):
    """Queue entries the miner hasn't reached within an hour."""
    q = os.path.join(config.home(), "queue.jsonl")
    if not os.path.exists(q):
        return None
    oldest = None
    for line in open(q):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("state", "pending") == "pending" and e.get("ts"):
            oldest = min(oldest or e["ts"], e["ts"])
    if oldest and time.time() - oldest > QUEUE_MAX_AGE:
        return "miner is behind (sessions waiting over an hour)"
    return None


def _parked(cfg):
    p = os.path.join(config.home(), "attempts.json")
    if not os.path.exists(p):
        return None
    n = sum(1 for v in json.load(open(p)).values() if isinstance(v, dict) and v.get("parked"))
    return f"{n} session(s) failed mining 3 times and were parked (see {p})" if n else None


def check(cfg, jobs=()):
    """jobs: names of the jobs jarvisd actually runs (daemon.JOBS). Mining checks apply only
    when the miner runs: a queue nobody drains is not "behind" (PLAN D0 item 4)."""
    out = []
    checks = [_backup] + ([_miner, _parked] if "miner" in jobs else [])
    for f in checks:
        try:
            w = f(cfg)
        except Exception as e:
            w = f"{f.__name__.strip('_')} check failed: {e}"
        if w:
            out.append(w)
    return out
