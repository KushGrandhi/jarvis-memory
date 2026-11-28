#!/usr/bin/env python3
"""Claude Code / Codex Stop hook: snapshot the transcript and queue it for mining
(design §4.5). Stop fires after every turn, so this must be fast and must never
fail the session: errors go to $JARVIS_HOME/hook-errors.log and it always exits 0.
Installed at B3 cutover."""
import json
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
from jarvis import capture, config  # noqa: E402

try:
    d = json.load(sys.stdin)
    # capture needs only the blob store, not the vault: build the paths directly so a
    # missing vault setting can't lose a transcript
    cfg = config.Config(vault="", blobs=os.path.join(config.home(), "blobs", "sha256"),
                        ledger=os.path.join(config.home(), "ledger.jsonl"))
    if d.get("transcript_path"):
        capture.capture(cfg, d["transcript_path"], d.get("session_id"), d.get("cwd"))
except Exception:  # noqa: BLE001
    try:
        os.makedirs(config.home(), exist_ok=True)
        with open(os.path.join(config.home(), "hook-errors.log"), "a") as f:
            f.write(f"{time.ctime()} stop: {traceback.format_exc()}\n")
    except OSError:
        pass
sys.exit(0)
