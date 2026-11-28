"""In-memory adapters for every port. They exist to prove the ports are real seams (every
port suite runs against them and the real adapter) and to run service tests without disks,
git or models."""
import contextlib
import datetime
import hashlib
import math
import re
import threading


class MemoryBlobStore:
    def __init__(self):
        self.data = {}

    def put_bytes(self, data):
        d = hashlib.sha256(data).hexdigest()
        self.data.setdefault(d, bytes(data))
        return d

    def put_file(self, path):
        return self.put_bytes(open(path, "rb").read())

    def get(self, digest):
        return self.data.get(digest)

    def exists(self, digest):
        return digest in self.data

    def typed_index(self, digest):
        data = self.get(digest)
        if data is None:
            return None
        from .. import guard
        return guard.typed_entries(data)


class MemoryDerivedStore:
    def __init__(self):
        self.files = {}

    def write(self, rel, text):
        self.files[rel] = text

    def read(self, rel):
        return self.files.get(rel)

    def paths(self, prefix=""):
        return sorted(r for r in self.files if r.startswith(prefix))

    def remove(self, rel):
        self.files.pop(rel, None)


class MemoryStateStore:
    def __init__(self):
        self.docs = {}

    def load(self, name, default):
        import copy
        return copy.deepcopy(self.docs[name]) if name in self.docs else default

    def save(self, name, obj):
        import copy
        self.docs[name] = copy.deepcopy(obj)


class ThreadLock:
    def __init__(self):
        self._locks, self._guard = {}, threading.Lock()

    @contextlib.contextmanager
    def hold(self, name):
        with self._guard:
            lk = self._locks.setdefault(name, threading.RLock())
        with lk:
            yield


def _blob_id(text):
    data = text.encode("utf-8", "surrogateescape")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class MemoryVault:
    """Files in a dict; each commit stores the full snapshot, so revert is exact."""

    def __init__(self):
        self.files, self.commits = {}, []  # commits: newest last: {"id","time","subject","body","snap","paths"}
        self._lock = threading.RLock()

    def read(self, rel):
        return self.files.get(rel)

    def write(self, rel, text):
        self.files[rel] = text

    def delete(self, rel):
        self.files.pop(rel, None)

    def paths(self, prefix=""):
        return sorted(r for r in self.files if r.startswith(prefix) and r.endswith(".md"))

    def _head(self):
        return self.commits[-1]["snap"] if self.commits else {}

    def commit(self, actor, reason, paths=None, model="n/a", session=None, trailers=()):
        head = self._head()
        changed = sorted(p for p in set(head) | set(self.files) if head.get(p) != self.files.get(p)
                         and (paths is None or p in paths))
        if not changed:
            return []
        snap = dict(head)
        for p in changed:
            if p in self.files:
                snap[p] = self.files[p]
            else:
                snap.pop(p, None)
        body = "\n".join([f"Actor: {actor}", f"Session: {session or 'n/a'}", f"Model: {model}", f"Reason: {reason}",
                          *trailers])
        cid = hashlib.sha1(f"{len(self.commits)}{body}{sorted(snap.items())}".encode()).hexdigest()
        self.commits.append({"id": cid, "time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                             "subject": f"{actor}: {', '.join(changed[:3])}", "body": body, "snap": snap,
                             "paths": changed})
        return [cid]

    def committed_ids(self):
        return {_blob_id(t) for t in self._head().values()}

    def content_id(self, text):
        return _blob_id(text)

    def note_time(self, rel):
        for c in reversed(self.commits):
            if rel in c["paths"]:
                return c["time"]
        return None

    def log(self, n=20):
        return [{k: c[k] for k in ("id", "time", "subject", "body")} for c in reversed(self.commits)][:n]

    @contextlib.contextmanager
    def transaction(self):
        with self._lock:
            yield

    def flush(self):
        return []  # no editors write behind a memory vault's back

    def revert(self, commit_id, actor="unknown", reason="undo"):
        i = next(i for i, c in enumerate(self.commits) if c["id"] == commit_id)
        before = self.commits[i - 1]["snap"] if i else {}
        for p in self.commits[i]["paths"]:
            if p in before:
                self.files[p] = before[p]
            else:
                self.files.pop(p, None)
        made = self.commit(actor, reason, paths=self.commits[i]["paths"], trailers=[f"Reverts: {commit_id}"])
        return made[0] if made else ""


class HashEmbedder:
    """Deterministic bag-of-words vectors: no model, same text -> same vector. For tests and
    for proving the Embedder port; useless for meaning."""

    def __init__(self, dim=64):
        self.dim = dim

    def embed(self, texts, timeout=60, purpose="document"):  # purpose: same vectors either way
        out = []
        for t in texts:
            v = [0.0] * self.dim
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % self.dim] += 1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out

    def model_id(self, timeout=2):
        return f"hash:{self.dim}"


class MemoryIndex:
    """Keyword-only index over a VaultStore (+ DerivedStore): word-overlap scoring, the same
    visibility rules as the real index (superseded hidden, other projects' notes hidden)."""

    WORD = re.compile(r"[a-z0-9]{3,}")

    def __init__(self, vault, derived=None):
        self.vault, self.derived, self.docs = vault, derived, {}

    def update(self):
        from .. import index, notes
        srcs = {r: self.vault.read(r) for r in self.vault.paths()}
        if self.derived is not None:
            srcs.update({r: self.derived.read(r) for r in self.derived.paths(index.TRANSCRIPTS) if r not in srcs})
        removed = [r for r in self.docs if r not in srcs]
        for r in removed:
            del self.docs[r]
        changed = 0
        for rel, text in srcs.items():
            if text is None or self.docs.get(rel, {}).get("text") == text:
                continue
            m = notes.meta(text) or {}
            self.docs[rel] = {"text": text, "name": m.get("name") or index.note_name(rel), "kind": index.kind_of(rel),
                              "scope": m.get("scope"), "active": not m.get("superseded_by"),
                              "paths": m.get("paths") or [], "words": set(self.WORD.findall(text.lower()))}
            changed += 1
        return {"indexed": changed, "removed": len(removed)}

    def rebuild(self):
        self.docs = {}
        return self.update()

    def _visible(self, d, scope, kinds):
        return d["active"] and (not kinds or d["kind"] in kinds) and (not d["scope"] or d["scope"] == scope)

    def search(self, query, k=5, scope=None, exclude=(), kinds=None):
        q = set(self.WORD.findall(query.lower()))
        hits = []
        for rel, d in self.docs.items():
            if d["name"] in exclude or not self._visible(d, scope, kinds):
                continue
            s = len(q & d["words"]) / (len(q) or 1)
            if s > 0:
                hits.append({"path": rel, "name": d["name"], "kind": d["kind"], "heading": "",
                             "text": d["text"][:1500], "score": s})
        return sorted(hits, key=lambda h: (-h["score"], h["path"]))[:k]

    def neighbours(self, text, k=12, kinds=("note",)):
        return [(h["score"], h["path"]) for h in self.search(text, k=k, kinds=kinds, scope=None)]

    def scope_for(self, cwd):
        best, best_len = None, -1
        for d in self.docs.values():
            for p in d["paths"]:
                if cwd and (cwd == p or cwd.startswith(p.rstrip("/") + "/")) and len(p) > best_len:
                    best, best_len = d["name"], len(p)
        return best

    def projects(self):
        return [(d["scope"] or d["name"], d["paths"]) for d in self.docs.values() if d["active"] and d["paths"]]

    def flagged_notes(self, scope):
        from .. import notes
        out = []
        for rel, d in self.docs.items():
            m = notes.meta(d["text"]) or {}
            rule, core = notes._truthy(m.get("rule")), notes._truthy(m.get("core"))
            if (rule or core) and d["active"] and (not d["scope"] or d["scope"] == scope):
                out.append({"path": rel, "name": d["name"], "description": m.get("description", ""),
                            "rule": int(rule), "core": int(core), "scope": d["scope"]})
        return sorted(out, key=lambda r: (-r["core"], r["scope"] is None, r["name"]))

    def scope_notes(self, scope):
        from .. import notes
        return sorted(({"name": d["name"], "description": (notes.meta(d["text"]) or {}).get("description", "")}
                       for d in self.docs.values() if d["active"] and (d["scope"] == scope or d["name"] == scope)),
                      key=lambda r: r["name"])

    def candidates(self, query, k, timeout):
        """Word overlap stands in for meaning: distance = 1 - share of the query's words found."""
        q = set(self.WORD.findall(query.lower()))
        rows = [{"path": rel, "name": d["name"], "scope": d["scope"], "kind": d["kind"],
                 "distance": 1 - len(q & d["words"]) / (len(q) or 1)}
                for rel, d in self.docs.items() if d["active"]]
        return sorted(rows, key=lambda r: (r["distance"], r["path"]))[:k]

    def keyword(self, query, k=5, scope=None, exclude=(), kinds=None):
        return self.search(query, k=k, scope=scope, exclude=exclude, kinds=kinds)
