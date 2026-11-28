"""Where Jarvis keeps things. The vault must be configured explicitly: no fallback,
so a misconfigured process can never quietly read or write the wrong notes."""
import json
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    vault: str   # git repo of markdown notes (the source of truth)
    blobs: str   # content-addressed raw sources, outside git
    ledger: str  # Claude Code write ledger (PostToolUse hook)


def home():
    return os.path.expanduser(os.environ.get("JARVIS_HOME", "~/.jarvis"))


def raw():
    """The whole config.json as a dict ({} if absent)."""
    p = os.path.join(home(), "config.json")
    return json.load(open(p)) if os.path.exists(p) else {}


def excluded(cwd):
    """True if cwd is inside a folder listed in config "exclude_cwds": sessions there are
    never captured or turned into episodes. Compared case-insensitively (macOS paths)."""
    if not cwd:
        return False
    c = os.path.realpath(os.path.expanduser(cwd)).lower()
    for p in raw().get("exclude_cwds", []):
        p = os.path.realpath(os.path.expanduser(p)).lower()
        if c == p or c.startswith(p + "/"):
            return True
    return False


def load():
    cfg_path = os.path.join(home(), "config.json")
    cfg = raw()
    vault = os.environ.get("JARVIS_VAULT") or cfg.get("vault")
    if not vault:
        raise SystemExit(f"jarvis: no vault configured (set JARVIS_VAULT or 'vault' in {cfg_path})")
    return Config(
        vault=os.path.realpath(os.path.expanduser(vault)),
        blobs=os.path.join(home(), "blobs", "sha256"),
        ledger=os.path.join(home(), "ledger.jsonl"),
    )
