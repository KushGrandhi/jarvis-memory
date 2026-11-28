"""Filesystem adapters: blobs, derived files, JSON state, the queue over state, flock."""
import contextlib
import fcntl
import functools
import hashlib
import json
import os
import tempfile


def _atomic_write(path, data: bytes):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


class LocalBlobStore:
    """Content-addressed files under `root` (today's ~/.jarvis/blobs/sha256)."""

    def __init__(self, root):
        self.root = root

    def put_bytes(self, data):
        digest = hashlib.sha256(data).hexdigest()
        dest = os.path.join(self.root, digest)
        if not os.path.exists(dest):
            _atomic_write(dest, data)
        return digest

    def put_file(self, path):
        return self.put_bytes(open(path, "rb").read())  # the hashed bytes are the written bytes

    def get(self, digest):
        p = os.path.join(self.root, digest)
        if not os.path.exists(p):
            return None
        data = open(p, "rb").read()
        return data if hashlib.sha256(data).hexdigest() == digest else None

    def exists(self, digest):
        return os.path.exists(os.path.join(self.root, digest))

    def typed_index(self, digest):
        return typed_index_of(self, digest)


@functools.lru_cache(maxsize=64)
def _typed_cached(root, digest):
    from .. import guard
    return guard._typed_index(root, digest)


def typed_index_of(store, digest):
    """Kush-typed entries of a blob, parsed by the trust code. Cached per (store, digest):
    a digest names fixed bytes, so the answer never changes."""
    if isinstance(store, LocalBlobStore):
        return _typed_cached(store.root, digest)
    data = store.get(digest)
    if data is None:
        return None
    from .. import guard
    return guard.typed_entries(data)


class LocalDerivedStore:
    def __init__(self, root):
        self.root = root

    def _p(self, rel):
        p = os.path.normpath(os.path.join(self.root, rel))
        if not p.startswith(os.path.normpath(self.root) + os.sep):
            raise ValueError(f"path escapes the derived store: {rel}")
        return p

    def write(self, rel, text):
        _atomic_write(self._p(rel), text.encode("utf-8"))

    def read(self, rel):
        try:
            return open(self._p(rel), encoding="utf-8", errors="replace").read()
        except OSError:
            return None

    def paths(self, prefix=""):
        out = []
        for root, _d, names in os.walk(self.root):
            for n in names:
                if n.startswith(".tmp-"):
                    continue
                rel = os.path.relpath(os.path.join(root, n), self.root)
                if rel.startswith(prefix):
                    out.append(rel)
        return sorted(out)

    def remove(self, rel):
        with contextlib.suppress(FileNotFoundError):
            os.remove(self._p(rel))


class JsonStateStore:
    """Named JSON (or JSONL for names ending .jsonl) documents in `root`, replaced atomically.
    The same files today's code reads through capture.load/save."""

    def __init__(self, root):
        self.root = root

    def load(self, name, default):
        p = os.path.join(self.root, name)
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

    def save(self, name, obj):
        if name.endswith(".jsonl"):
            data = "".join(json.dumps(x) + "\n" for x in obj)
        else:
            data = json.dumps(obj, indent=1, sort_keys=True)
        _atomic_write(os.path.join(self.root, name), data.encode("utf-8"))


class StateQueue:
    """The capture queue as one state document (queue.jsonl), changed under the state lock."""

    NAME = "queue.jsonl"

    def __init__(self, state, lock):
        self.state, self.lock = state, lock

    def pending(self):
        return list(self.state.load(self.NAME, []))

    def put(self, entry):
        with self.lock.hold("state"):
            q = [e for e in self.state.load(self.NAME, []) if e.get("session") != entry["session"]]
            self.state.save(self.NAME, q + [entry])

    def remove(self, session):
        with self.lock.hold("state"):
            self.state.save(self.NAME, [e for e in self.state.load(self.NAME, []) if e.get("session") != session])


class FlockLock:
    """Cross-process locks as flock'ed files in `root` (`state` = today's state.lock)."""

    def __init__(self, root):
        self.root = root

    @contextlib.contextmanager
    def hold(self, name):
        os.makedirs(self.root, exist_ok=True)
        with open(os.path.join(self.root, f"{name}.lock"), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class HashedFileTokens:
    """tokens.json in a StateStore: {device: {"sha256", "created", "revoked"}}. Tokens are never stored."""

    NAME = "tokens.json"

    def __init__(self, state, lock):
        self.state, self.lock = state, lock

    def add(self, device):
        import secrets
        import time
        if not device or not all(ch.isalnum() or ch in "-_." for ch in device):
            raise ValueError("device ids are letters, digits, '-', '_' or '.'")
        token = secrets.token_urlsafe(32)
        with self.lock.hold("state"):
            t = self.state.load(self.NAME, {})
            t[device] = {"sha256": _token_hash(token), "created": time.time(), "revoked": False}
            self.state.save(self.NAME, t)
        return token

    def device_for(self, token):
        import hmac
        if not token:
            return None
        h = _token_hash(token)
        for device, rec in self.state.load(self.NAME, {}).items():
            if hmac.compare_digest(rec.get("sha256", ""), h) and not rec.get("revoked"):
                return device
        return None

    def revoke(self, device):
        with self.lock.hold("state"):
            t = self.state.load(self.NAME, {})
            if device not in t:
                return False
            t[device]["revoked"] = True
            self.state.save(self.NAME, t)
            return True

    def devices(self):
        return [{"device": d, "created": r.get("created"), "revoked": bool(r.get("revoked"))}
                for d, r in sorted(self.state.load(self.NAME, {}).items())]
