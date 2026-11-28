"""jarvisd: the long-running Jarvis service (design §4.3).

- Keeps the index connection and Python warm, so a prompt costs one socket round
  trip (the per-prompt reindex of v1 failed at 10k notes and after edits).
- A watcher reindexes changed notes in the background and commits edits from
  editors (Obsidian, a future Jarvis editor) after they settle.
- Health checks feed a one-line warning into the session block, because with no
  manual commands silent failure is the main risk.

Started on demand by the hooks (bin/jarvis-context), not by launchd: macOS only
lets a launchd job read ~/Documents after a manual privacy grant, while a process
started from a Claude Code session inherits the terminal's access. For the same
reason scheduled work (backup, mining) runs here, from `JOBS`.
"""
import fcntl
import json
import os
import socketserver
import threading
import time

from . import committer, config, context, health, index, version

POLL_SECONDS = 2
JOBS = []  # (name, every_seconds, fn(cfg)) - registered by the modules that own them
SETTLE_SECONDS = 3  # an edit must be quiet this long before the watcher commits it


def socket_path():
    # unix socket paths are limited to ~104 bytes; JARVIS_SOCKET allows a short one
    return os.environ.get("JARVIS_SOCKET") or os.path.join(config.home(), "jarvisd.sock")


def db_path():
    return os.path.join(config.home(), "index.db")


class State:
    def __init__(self, cfg, mode="server"):
        self.cfg = cfg
        self.mode = mode  # "server" | "replica" (read-only follower: never commits)
        self.blobs_store = None  # replica: SnapshotBlobs; server: the local BlobStore (made on demand)
        self.db = index.connect(db_path())
        self.lock = threading.Lock()  # one sqlite connection, serialised
        self.index_lock = threading.Lock()  # one index writer at a time (watcher, admin reindex)
        self.warnings = {}            # source -> message
        self.last_index = None
        self.code = version.code_hash()  # the code this process loaded (it is never reloaded)


def watcher(state, stop):
    """Reindex and commit in the background; never let an error kill the loop."""
    wdb = index.connect(db_path())
    pending_since = None
    while not stop.is_set():
        try:
            with state.index_lock:
                w = index.ensure_model(wdb)
                if w:
                    state.warnings["model"] = w
                else:
                    state.warnings.pop("model", None)
                state.last_index = index.index(wdb, state.cfg.vault, use_vectors="model" not in state.warnings)
            # commit editor changes once they have settled (a replica never writes)
            if state.mode != "replica" and committer._changed(state.cfg.vault):
                pending_since = pending_since or time.time()
                if time.time() - pending_since >= SETTLE_SECONDS:
                    committer.commit(state.cfg)
                    pending_since = None
            else:
                pending_since = None
            state.warnings.pop("watcher", None)
        except Exception as e:  # keep serving stale results rather than dying
            state.warnings["watcher"] = f"watcher error: {e}"
        stop.wait(POLL_SECONDS)


def scheduler(state, stop):
    """Run JOBS on their intervals. A job's failure becomes a health warning."""
    last = {name: time.time() for name, _, _ in JOBS}  # first run one interval after start, never at boot
    while not stop.is_set():
        for name, every, fn in JOBS:
            if time.time() - last.get(name, 0) >= every:
                last[name] = time.time()
                try:
                    fn(state.cfg)
                    state.warnings.pop(name, None)
                except Exception as e:
                    state.warnings[name] = f"{name} failed: {e}"
        stop.wait(30)


def handle(state, req):
    op, cwd = req.get("op"), req.get("cwd") or ""
    if op == "verify":  # the hub's pre-receive guard: are this note's flags backed? (no index, no lock)
        from .core import sources
        blobs_store = getattr(state, "blobs_store", None)
        if blobs_store is None:
            from .adapters.fs import LocalBlobStore
            blobs_store = LocalBlobStore(state.cfg.blobs)
        ok, why, _ = sources.verify(req.get("text") or "", blobs_store.typed_index)
        return json.dumps({"ok": ok, "reason": why}) + "\n"
    if op == "hub_pushed":  # someone pushed to the hub: pull it into this vault, off the request thread
        def _pull():
            from . import hub, remote
            try:
                remote.ensure(state.cfg)
                state.warnings.pop("hub", None)
                state.last_pull = hub.pull(state.cfg)
            except Exception as e:  # noqa: BLE001 - surfaced as a health line
                state.warnings["hub"] = f"hub pull failed: {e}"
        threading.Thread(target=_pull, daemon=True).start()
        return "ok\n"
    with state.lock:
        if op == "session":
            warns = list(state.warnings.values()) + health.check(state.cfg, {name for name, _, _ in JOBS})
            if _from_device(req):
                return _device_session(state, req, cwd, warns)[0]
            text, _ = context.session_block(state.db, state.cfg.vault, cwd, warns, blobs_dir=state.cfg.blobs)
            return text
        if op == "prompt":
            # Per-prompt hints are off unless config `prompt_hints` is true or the request asks
            # (the gate's frozen V arm). Real-session audit: ~2-3 of 42 prompts got relevant hits.
            if not (req.get("hints") or config.raw().get("prompt_hints")):
                return ""
            if _from_device(req):
                return _device_prompt(state, req, cwd)
            _, injected = context.session_block(state.db, state.cfg.vault, cwd)
            text, _, _ = context.prompt_block(state.db, state.cfg.vault, req.get("prompt", ""), cwd,
                                                  exclude=injected, full_text=bool(req.get("full_text")))
            return text
        if op == "status":
            return json.dumps({"warnings": state.warnings, "last_index": state.last_index,
                               "code": state.code, "pid": os.getpid()}) + "\n"
    return ""


DEVICE_KEYS = ("git_root", "home", "device")
DEVICE_LABEL = "Kush's Jarvis memory"


def _from_device(req):
    """A request that says where it comes from (an edge on any machine): the server uses the
    device's own cwd, git root and home, and never resolves them on its own disk."""
    return any(req.get(k) is not None for k in DEVICE_KEYS)


def _device_ports(state):
    context._sync()
    P = context._Local(state.db, state.cfg.vault, state.cfg.blobs)
    if state.blobs_store is not None:
        P.blobs = state.blobs_store  # a replica's typed quotes come from its snapshot
    return P


def _device_session(state, req, cwd, warns=()):
    from .services import context as svc
    P = _device_ports(state)
    scope = svc.resolve_scope(P, cwd, req.get("git_root"), req.get("home"), req.get("device"))
    return svc.session(P, cwd, warns, home=req.get("home"), label=DEVICE_LABEL,
                       search_cmd=req.get("search_cmd") or svc.DEFAULT_SEARCH, scope=scope)


def _device_prompt(state, req, cwd):
    from .services import context as svc
    P = _device_ports(state)
    scope = svc.resolve_scope(P, cwd, req.get("git_root"), req.get("home"), req.get("device"))
    _, injected = svc.session(P, cwd, home=req.get("home"), scope=scope)
    text, _, _ = svc.prompt(P, req.get("prompt", ""), cwd, exclude=injected, full_text=bool(req.get("full_text")),
                            home=req.get("home"), label=DEVICE_LABEL,
                            search_cmd=req.get("search_cmd") or svc.DEFAULT_SEARCH, scope=scope)
    return text


def start(cfg=None, mode="server"):
    """Take the single-writer lock and start the background threads.
    -> (state, stop, lockfile), or None if another jarvisd already holds the lock.
    Every front end (unix socket, HTTP) goes through here, so there is only ever one writer."""
    os.makedirs(config.home(), exist_ok=True)
    single = open(os.path.join(config.home(), "jarvisd.lock"), "w")
    try:
        fcntl.flock(single, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        single.close()
        return None
    state = State(cfg or config.load(), mode)
    if mode == "replica":
        from .replica import TYPED, SnapshotBlobs
        state.blobs_store = SnapshotBlobs(os.path.join(config.home(), TYPED))
    stop = threading.Event()
    threading.Thread(target=watcher, args=(state, stop), daemon=True).start()
    threading.Thread(target=scheduler, args=(state, stop), daemon=True).start()
    threading.Thread(target=lambda: _quiet(index.embed, ["warm"], 120), daemon=True).start()
    return state, stop, single


def serve(cfg=None):
    # one jarvisd at a time: two hooks may race to start it, and a second instance
    # must never steal the first one's socket
    started = start(cfg)
    if not started:
        return
    state, stop, _single = started
    serve_socket(state)


def serve_socket(state):
    """The unix-socket front end (today's hooks). Blocks; run it in a thread next to HTTP."""
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                out = handle(state, json.loads(self.rfile.readline() or b"{}"))
            except Exception as e:
                out = ""
                state.warnings["request"] = f"request error: {e}"
            self.wfile.write(out.encode())

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    path = socket_path()
    if os.path.exists(path):
        os.unlink(path)
    with Server(path, Handler) as srv:
        os.chmod(path, 0o600)
        srv.serve_forever()


def _quiet(fn, *args):
    try:
        fn(*args)
    except Exception:
        pass
