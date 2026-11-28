"""The scheduled drain (design §4.5): sweep -> miner -> curator.

jarvisd runs it every 15 minutes (launchd can't: macOS blocks launchd jobs from
reading ~/Documents without a manual privacy grant). It must never raise into the
daemon, so each step is guarded on its own: a failed miner still lets the curator
resolve what was already staged. One line per run goes to $JARVIS_HOME/drain.log.
"""
import fcntl
import json
import os
import time
import traceback

from . import capture, config, curator, llm, miner


def drain(cfg, backend=None, roots=capture.ROOTS):
    """-> {step: result or "error: ..."}; {"skipped": ...} if a drain is already running."""
    os.makedirs(config.home(), exist_ok=True)
    out, t0 = {}, time.time()
    with open(capture.path("drain.lock"), "w") as lk:
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"skipped": "another drain is running"}
        try:
            backend = backend or llm.from_config()
        except Exception as e:  # noqa: BLE001
            out["backend"] = f"error: {e}"
        steps = [("sweep", lambda: len(capture.sweep(cfg, roots=roots)))]
        if backend is not None:
            steps += [("miner", lambda: miner.run(cfg, backend)), ("curator", lambda: curator.run(cfg, backend))]
        for name, fn in steps:
            try:
                out[name] = fn()
            except Exception:  # noqa: BLE001 - logged, never raised into jarvisd
                out[name] = "error: " + traceback.format_exc(limit=3)
        out["seconds"] = round(time.time() - t0, 1)
        try:
            with open(capture.path("drain.log"), "a") as f:
                f.write(json.dumps({"ts": t0, **out}, default=str) + "\n")
        except OSError:
            pass
    return out
