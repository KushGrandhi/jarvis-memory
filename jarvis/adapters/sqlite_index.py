"""Index over SQLite: FTS5 keywords + sqlite-vec vectors, fused (today's jarvis/index.py)."""
import os

from .. import index


class SqliteVecIndex:
    def __init__(self, path, vault_root, embedder, derived_root=None, db=None):
        self.path, self.vault_root, self.embedder, self.derived_root = path, vault_root, embedder, derived_root
        self.db = db if db is not None else index.connect(path)  # public: legacy callers pass `db` around

    @classmethod
    def from_db(cls, db, vault_root, embedder=None, derived_root=None):
        """Wrap an already open index connection (the daemon's), for the legacy entry points."""
        from .. import embedder as emb
        return cls(None, vault_root, embedder or emb.default(), derived_root, db=db)

    def _embed(self, texts, timeout=60, purpose="document"):
        return index.embed_with(self.embedder.embed, texts, timeout, purpose)

    def update(self, use_vectors=True):
        return index.index(self.db, self.vault_root, use_vectors=use_vectors, embed_fn=self._embed,
                           derived=self.derived_root)

    def rebuild(self):
        index.reset(self.db)
        return self.update()

    def search(self, query, k=5, scope=None, exclude=(), kinds=None):
        hits, _ = index.search(self.db, query, k=k, scope=scope, exclude=exclude, kinds=kinds, embed_fn=self._embed)
        return [{"path": h["path"], "name": h.get("name"), "kind": h.get("kind"), "heading": h.get("heading"),
                 "text": h.get("text"), "score": float(h.get("score") or 0)} for h in hits]

    def neighbours(self, text, k=12, kinds=("note",)):
        try:
            return index.neighbours(self.db, text, k=k, kinds=kinds, embed_fn=self._embed)
        except OSError:
            return []

    def scope_for(self, cwd):
        return index.scope_for(self.db, cwd)

    def projects(self):
        import json
        rows = self.db.execute("SELECT name, scope, paths FROM notes WHERE paths IS NOT NULL AND active=1").fetchall()
        return [(scope or name, json.loads(paths)) for name, scope, paths in rows]

    def flagged_notes(self, scope):
        rows = self.db.execute("SELECT path, name, description, rule, core, scope FROM notes "
                               "WHERE (core=1 OR rule=1) AND active=1 AND (scope IS NULL OR scope=?) "
                               "ORDER BY core DESC, scope IS NULL, name", (scope,)).fetchall()
        return [dict(zip(("path", "name", "description", "rule", "core", "scope"), r)) for r in rows]

    def scope_notes(self, scope):
        rows = self.db.execute("SELECT name, description FROM notes WHERE (scope=? OR name=?) AND active=1 "
                               "ORDER BY name", (scope, scope)).fetchall()
        return [{"name": n, "description": d} for n, d in rows]

    def candidates(self, query, k, timeout):
        qv = self._embed([query[:2000]], timeout=timeout, purpose="query")[0]
        return [{"path": r["path"], "name": r["name"], "scope": r["scope"], "kind": r["kind"],
                 "distance": r["distance"]} for r in index.nearest(self.db, qv, k)]

    def keyword(self, query, k=5, scope=None, exclude=(), kinds=None):
        if kinds is not None and scope is None and not exclude:  # the curator's plain keyword neighbours
            rows = index.keyword(self.db, query[:2000], k, kinds=tuple(kinds))
            return [{"path": r["path"], "name": r.get("name"), "kind": r.get("kind"), "heading": r.get("heading"),
                     "text": r.get("text"), "score": float(r.get("bm25") or 0)} for r in rows]
        hits, _ = index.search(self.db, query[:2000], k=k, scope=scope, embed_timeout=0, exclude=set(exclude),
                               embed_fn=self._embed, kinds=kinds)
        return [{"path": h["path"], "name": h.get("name"), "kind": h.get("kind"), "heading": h.get("heading"),
                 "text": h.get("text"), "score": float(h.get("score") or 0)} for h in hits]

    def close(self):
        self.db.close()


def default_path(cfg):
    from .. import config
    return os.path.join(config.home(), "index.db")
