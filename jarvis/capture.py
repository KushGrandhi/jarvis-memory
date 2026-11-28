"""Transcript capture (design §4.5 step 1): snapshot a transcript into blobs/ and
queue it for mining, keyed by (session, byte offset already mined).

Stop fires after every turn. A session that grows while queued gets a fresh snapshot,
so the store never stops at a stale copy. To keep growth linear, the snapshot it
replaces becomes a garbage candidate; collect() deletes a candidate only when nothing
cites it (queue, miner state, staged candidates, the vault's notes and its whole git
history) and its session isn't being mined right now. Anything in doubt is kept.

sweep() catches transcripts that never fired Stop (killed sessions) or grew since,
and is also how past sessions are backfilled.
"""
import contextlib
import fcntl
import glob
import json
import os
import re
import subprocess
import time

from . import blobs, config, trust

ROOTS = (("~/.claude/projects", "claude"), ("~/.codex/sessions", "codex"))
PEEK = 256 * 1024  # bytes read to classify a transcript


def path(name):
    return os.path.join(config.home(), name)


@contextlib.contextmanager
def state_lock():
    """One lock for the queue, staging and miner state files (hook vs drain)."""
    os.makedirs(config.home(), exist_ok=True)
    with open(path("state.lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def load(name, default):
    p = path(name)
    if not os.path.exists(p):
        return default
    if name.endswith(".jsonl"):
        out = []
        for line in open(p):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out
    return json.load(open(p))


def save(name, obj):
    """Atomic replace, so a crash never leaves half a state file."""
    os.makedirs(config.home(), exist_ok=True)
    tmp = path(name) + ".tmp"
    with open(tmp, "w") as f:
        if name.endswith(".jsonl"):
            f.writelines(json.dumps(x) + "\n" for x in obj)
        else:
            json.dump(obj, f, indent=1, sort_keys=True)
    os.replace(tmp, path(name))


def harness_of(transcript_path):
    return "codex" if "/.codex/" in transcript_path else "claude"


def _peek(transcript_path):
    with open(transcript_path, "rb") as f:
        head = f.read(PEEK)
    for line in head.split(b"\n"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            yield d


def describe(transcript_path, harness=None):
    """-> (session_id, cwd, automation). `automation`: a run no human typed into:
    Jarvis's own `claude -p` (entrypoint sdk-cli) or `codex exec` (source exec).
    trust drops their entries anyway; skipping them saves blobs and model calls."""
    session = cwd = None
    if (harness or harness_of(transcript_path)) == "codex":
        for d in _peek(transcript_path):
            if d.get("type") == "session_meta":
                p = d.get("payload") or {}
                return p.get("id"), p.get("cwd"), p.get("source") == "exec"
        return None, None, False
    entrypoints = set()
    for d in _peek(transcript_path):
        session, cwd = session or d.get("sessionId"), cwd or d.get("cwd")
        if d.get("entrypoint"):
            entrypoints.add(d["entrypoint"])
    automation = bool(entrypoints) and not entrypoints & set(trust.HUMAN_ENTRYPOINTS)
    return session, cwd, automation


PATH_KEYS = ("cwd", "workdir", "file_path", "filePath", "path", "notebook_path", "target_file", "directory")
PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.M)


def _paths(obj):
    """Every cwd / file path field anywhere in one transcript entry (tool inputs included;
    Codex keeps its tool arguments as a JSON string)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in PATH_KEYS and isinstance(v, str):
                yield v
            elif k == "input" and isinstance(v, str) and "*** " in v:  # Codex apply_patch
                yield from PATCH_FILE.findall(v)
            elif k == "arguments" and isinstance(v, str) and v.startswith("{"):
                try:
                    yield from _paths(json.loads(v))
                except ValueError:
                    pass
            else:
                yield from _paths(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _paths(v)


def excluded_session(transcript_path, *cwds):
    """True if the session ever worked inside an excluded folder: any cwd it moved through
    or any file path a tool touched. Paths only mentioned in prose don't count, and
    neither does Bash run from a parent folder without a workdir (a known gap, PLAN §4)."""
    if not config.raw().get("exclude_cwds"):
        return False
    if any(config.excluded(c) for c in cwds):
        return True
    with open(transcript_path, "rb") as f:
        return _excluded_lines(f)


def excluded_bytes(data, *cwds):
    """excluded_session for uploaded transcript bytes (the server's own check on uploads)."""
    if not config.raw().get("exclude_cwds"):
        return False
    return any(config.excluded(c) for c in cwds if c) or _excluded_lines(data.split(b"\n"))


def _excluded_lines(lines):
    for line in lines:
        if b'/' not in line and b'~' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if any(config.excluded(p) for p in _paths(d) if p.startswith(("/", "~"))):
            return True
    return False


MINING_STALE = 6 * 3600  # a mining marker older than this is from a crashed miner


def _referenced(cfg, digest):
    """Is a blob cited anywhere? -> False, True, or "history" (cited in git history,
    which is permanent). Errors count as cited. Caller holds state_lock."""
    for name in ("queue.jsonl", "miner.json", "staged.jsonl", "curator.json"):
        p = path(name)
        if os.path.exists(p) and digest in open(p).read():
            return True
    r = subprocess.run(["grep", "-rqF", "--include=*.md", "--exclude-dir=.git", digest, cfg.vault])
    if r.returncode != 1:  # 0 = found, 2 = error
        return True
    for flag in ("-S", "--grep="):  # notes and commit trailers anywhere in history
        r = subprocess.run(["git", "-C", cfg.vault, "--no-optional-locks", "log", "--all", "--format=%H",
                            "-n1", flag + digest], capture_output=True, text=True)
        if r.returncode:
            return True
        if r.stdout.strip():
            return "history"
    return False


def supersede(session, digest):
    """Mark a snapshot that a newer one replaced as a garbage candidate. Caller holds state_lock."""
    gc = load("gc.json", [])
    if digest and not any(g["blob"] == digest for g in gc):
        save("gc.json", gc + [{"blob": digest, "session": session}])


def collect(cfg):
    """Delete garbage candidates nothing cites, skipping sessions mid-mining. -> deleted digests."""
    gone = []
    with state_lock():
        now = time.time()
        busy = {s for s, ts in load("mining.json", {}).items() if now - ts < MINING_STALE}
        keep = []
        for g in load("gc.json", []):
            f = os.path.join(cfg.blobs, g["blob"])
            if not os.path.exists(f):
                continue
            if g["session"] in busy:
                keep.append(g)
                continue
            cited = _referenced(cfg, g["blob"])
            if cited == "history":
                continue  # cited forever: stop re-checking it
            if cited:
                keep.append(g)
                continue
            os.remove(f)
            gone.append(g["blob"])
        save("gc.json", keep)
    return gone


def mined_offset(session):
    return (load("miner.json", {}).get(session) or {}).get("offset", 0)


def capture(cfg, transcript_path, session_id=None, cwd=None, harness=None):
    """Snapshot + queue one transcript. -> the queue entry, or None if skipped.
    `harness` ("claude" | "codex") defaults to a guess from the path."""
    tp = os.path.realpath(os.path.expanduser(transcript_path))
    if not os.path.isfile(tp) or "/subagents/" in tp:
        return None  # subagent traffic is never Kush
    harness = harness or harness_of(tp)
    sess, tcwd, automation = describe(tp, harness)
    session_id = session_id or sess or os.path.splitext(os.path.basename(tp))[0]
    size = os.path.getsize(tp)
    excluded = not automation and excluded_session(tp, cwd, tcwd)  # slow on big files: outside the lock
    from .client import where
    here = where(cwd or tcwd) if (cwd or tcwd) else {}  # resolved on this device, for the server's scope
    with state_lock():
        if automation or excluded:
            skip = load("skip.json", {})
            skip[tp] = size  # remembered so the sweep doesn't re-read it every drain
            save("skip.json", skip)
            return None
        if (load("attempts.json", {}).get(session_id) or {}).get("parked"):
            return None  # parked by the miner after repeated failures (reason in attempts.json)
        offset = mined_offset(session_id)
        queue = load("queue.jsonl", [])
        old = next((e for e in queue if e["session"] == session_id), None)
        if size <= offset or (old and size <= old["size"]):
            return None
        digest = blobs.put(cfg.blobs, tp)
        # `state`/`ts` are what health.py reads: a pending entry over an hour old warns.
        # Mined entries are removed from the queue rather than marked done. A session that
        # grew while queued gets its entry refreshed to the new snapshot (same ts), so the
        # blob store never stops at a stale copy while the miner is off.
        e = {"state": "pending", "session": session_id, "harness": harness, "path": tp, "blob": digest,
             "size": os.path.getsize(os.path.join(cfg.blobs, digest)), "offset": offset,
             "cwd": cwd or tcwd, "git_root": here.get("git_root"), "home": here.get("home"),
             "device": here.get("device"), "ts": old["ts"] if old else time.time()}
        save("queue.jsonl", [x for x in queue if x["session"] != session_id] + [e])
        if old and old["blob"] != digest:
            supersede(session_id, old["blob"])
    if old:
        collect(cfg)
    return e


def sweep(cfg, roots=ROOTS, min_age=600, now=None):
    """Queue every transcript that grew past what was captured and mined. Files
    touched in the last `min_age` seconds belong to a live session: its Stop hook
    queues them. Backfill = sweep(cfg, min_age=0)."""
    now = time.time() if now is None else now
    skip, state, out = load("skip.json", {}), load("miner.json", {}), []
    mined = {s.get("path"): s.get("offset", 0) for s in state.values()}
    for root, harness in roots:
        for tp in sorted(glob.glob(os.path.join(os.path.expanduser(root), "**", "*.jsonl"), recursive=True)):
            tp = os.path.realpath(tp)
            if "/subagents/" in tp:
                continue
            st = os.stat(tp)
            if now - st.st_mtime < min_age:
                continue
            # compare with what was MINED, not captured: a drain that died mid-way is redone
            if st.st_size > mined.get(tp, 0) and skip.get(tp) != st.st_size:
                e = capture(cfg, tp, harness=harness)
                if e:
                    out.append(e)
    return out
