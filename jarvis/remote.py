"""The vault's git remote (PLAN D0 foundations): a safety net before autonomous rewrites (D2+).

Laptop-local bare repo first (~/.jarvis/vault-remote.git), any server later: a server is just
another URL in config `vault_remote`. jarvisd pushes on a schedule, never inside a commit, so a
slow or missing remote can't hold the vault lock or block a hook.
"""
import os
import subprocess

from . import config

NAME = "jarvis"  # the remote's name inside the vault repo


def url():
    return os.path.expanduser(config.raw().get("vault_remote") or os.path.join(config.home(), "vault-remote.git"))


def _git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=120)


def ensure(cfg):
    """Create the local bare repo (if the URL is a path) and register it in the vault. Idempotent."""
    u = url()
    if "://" not in u and ":" not in u.split("/")[0] and not os.path.exists(u):
        os.makedirs(os.path.dirname(u), exist_ok=True)
        r = _git("init", "--bare", "--quiet", u)
        if r.returncode:
            raise RuntimeError(f"git init --bare {u}: {r.stderr.strip()}")
    have = _git("remote", "get-url", NAME, cwd=cfg.vault)
    if have.returncode:
        _git("remote", "add", NAME, u, cwd=cfg.vault)
    elif have.stdout.strip() != u:
        _git("remote", "set-url", NAME, u, cwd=cfg.vault)
    return u


def push(cfg):
    """Push the vault's current branch. Raises on failure, so jarvisd shows a health warning."""
    ensure(cfg)
    branch = _git("branch", "--show-current", cwd=cfg.vault).stdout.strip() or "main"
    r = _git("push", "--quiet", NAME, f"HEAD:refs/heads/{branch}", cwd=cfg.vault)
    if r.returncode:
        raise RuntimeError(f"vault push to {url()} failed: {r.stderr.strip()[-300:]}")
    return f"pushed {branch} to {url()}"
