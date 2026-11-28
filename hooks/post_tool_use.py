#!/usr/bin/env python3
"""Claude Code PostToolUse hook (Write|Edit|MultiEdit): record which bytes Claude wrote,
then commit that file at once, so a later editor save can't absorb Claude's change
into an 'unknown' commit. Installed at B3 cutover."""
import hashlib
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
from jarvis import committer, config  # noqa: E402


def main():
    d = json.load(sys.stdin)
    path = (d.get("tool_input") or {}).get("file_path")
    cfg = config.load()
    if not (path and os.path.exists(path) and os.path.realpath(path).startswith(cfg.vault + os.sep)):
        return
    rp = os.path.realpath(path)
    os.makedirs(os.path.dirname(cfg.ledger), exist_ok=True)
    with open(cfg.ledger, "a") as f:
        f.write(json.dumps({"path": rp, "sha256": hashlib.sha256(open(rp, "rb").read()).hexdigest(),
                            "session_id": d.get("session_id"), "tool": d.get("tool_name"), "ts": time.time()}) + "\n")
    committer.commit(cfg, paths=[os.path.relpath(rp, cfg.vault)])


try:
    main()
except BaseException as e:  # a hook must never break Claude's tool call
    print(f"jarvis post_tool_use: {e}", file=sys.stderr)
