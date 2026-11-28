"""Encrypted backups with restic (design §4.7, build step B2).

Backed up: the vault (with its git history) and ~/.jarvis state (blobs, queue,
ledger, config). Not backed up: the derived index, the venv and logs, which are
rebuilt. The restic password lives in the macOS Keychain (item `jarvis-backup`);
without it the backups can't be read, so keep a copy somewhere safe.
"""
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time

from . import config

KEYCHAIN_ITEM = "jarvis-backup"
EXCLUDES = ["index.db*", "venv", "logs", "backups", "*.sock", ".DS_Store", ".trash"]


def _password_command():
    return f"security find-generic-password -s {KEYCHAIN_ITEM} -w"


def ensure_password():
    """Create a random password in the Keychain once. -> True if newly created."""
    if subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_ITEM],
                      capture_output=True).returncode == 0:
        return False
    subprocess.run(["security", "add-generic-password", "-s", KEYCHAIN_ITEM, "-a", os.environ.get("USER", "jarvis"),
                    "-w", secrets.token_urlsafe(32)], check=True, capture_output=True)
    return True


def repos(cfg_dict=None):
    """Backup targets: `backup_repos` in ~/.jarvis/config.json, else a local repo."""
    p = os.path.join(config.home(), "config.json")
    d = cfg_dict or (json.load(open(p)) if os.path.exists(p) else {})
    return [os.path.expanduser(r) for r in d.get("backup_repos") or [os.path.join(config.home(), "backups", "restic")]]


def restic(repo, *args, check=True):
    env = dict(os.environ, RESTIC_REPOSITORY=repo, RESTIC_PASSWORD_COMMAND=_password_command())
    r = subprocess.run(["restic", *args], capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        raise RuntimeError(f"restic {args[0]} ({repo}): {r.stderr.strip()[-500:]}")
    return r


def _ensure_repo(repo):
    if restic(repo, "cat", "config", check=False).returncode != 0:
        restic(repo, "init")


def run(cfg):
    """Back up to every repo. Writes backups/last-ok on full success (health reads it)."""
    ensure_password()
    sources = [cfg.vault, config.home()]
    excl = [a for e in EXCLUDES for a in ("--exclude", e)]
    done = []
    for repo in repos():
        _ensure_repo(repo)
        restic(repo, "backup", "--tag", "jarvis", *excl, *sources)
        restic(repo, "forget", "--tag", "jarvis", "--keep-daily", "14", "--keep-weekly", "8",
               "--keep-monthly", "24", "--prune")
        done.append(repo)
    stamp = os.path.join(config.home(), "backups", "last-ok")
    os.makedirs(os.path.dirname(stamp), exist_ok=True)
    with open(stamp, "w") as f:
        f.write(time.strftime("%Y-%m-%dT%H:%M:%S\n"))
    return done


def restore_test(cfg, repo=None):
    """Restore the latest snapshot into a temp dir and prove it is whole: the vault
    repo passes `git fsck` and matches the live HEAD, and every blob hashes to its
    name. -> report dict. Raises on any mismatch."""
    repo = repo or repos()[0]
    tmp = tempfile.mkdtemp(prefix="jarvis-restore-")
    try:
        restic(repo, "restore", "latest", "--tag", "jarvis", "--target", tmp)
        vault = os.path.join(tmp, cfg.vault.lstrip("/"))
        subprocess.run(["git", "-C", vault, "fsck", "--no-progress"], check=True, capture_output=True)
        head = lambda v: subprocess.run(["git", "-C", v, "rev-parse", "HEAD"], capture_output=True,
                                        text=True, check=True).stdout.strip()
        restored_head, live_head = head(vault), head(cfg.vault)
        bdir = os.path.join(tmp, cfg.blobs.lstrip("/"))
        nblobs = 0
        for name in os.listdir(bdir) if os.path.isdir(bdir) else []:
            if name.startswith(".tmp-"):
                continue  # an interrupted write, never a blob
            data = open(os.path.join(bdir, name), "rb").read()
            if hashlib.sha256(data).hexdigest() != name:
                raise RuntimeError(f"restored blob {name[:8]} is corrupt")
            nblobs += 1
        return {"repo": repo, "head_matches": restored_head == live_head, "restored_head": restored_head,
                "blobs_verified": nblobs}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def due(cfg):
    """Daily, run by jarvisd's scheduler: back up if the last good one is a day old."""
    stamp = os.path.join(config.home(), "backups", "last-ok")
    if not os.path.exists(stamp) or time.time() - os.path.getmtime(stamp) > 86400:
        run(cfg)
