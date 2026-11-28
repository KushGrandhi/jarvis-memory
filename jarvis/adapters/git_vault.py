"""VaultStore over a git working tree: today's vault + committer (guard, trailers, revert)."""
import contextlib
import os

from .. import committer


class GitFsVault:
    def __init__(self, cfg, lock=None):
        self.cfg, self.root = cfg, cfg.vault
        self.lock = lock
        self._tx = 0

    def _p(self, rel):
        p = os.path.normpath(os.path.join(self.root, rel))
        if not p.startswith(os.path.normpath(self.root) + os.sep):
            raise ValueError(f"path escapes the vault: {rel}")
        return p

    def read(self, rel):
        try:
            return open(self._p(rel), encoding="utf-8", errors="surrogateescape").read()
        except OSError:
            return None

    def write(self, rel, text):
        """Atomic: a kill mid-write never leaves half a note."""
        p = self._p(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".jarvis-tmp"
        with open(tmp, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(text)
        os.replace(tmp, p)

    def delete(self, rel):
        with contextlib.suppress(FileNotFoundError):
            os.remove(self._p(rel))

    def paths(self, prefix=""):
        from .. import index
        return sorted(r for r in index.vault_files(self.root) if r.startswith(prefix))

    def commit(self, actor, reason, paths=None, model="n/a", session=None, trailers=()):
        return committer.commit(self.cfg, actor=actor, paths=paths, reason=reason, model=model, session=session,
                                trailers=tuple(trailers), locked=bool(self._tx))

    @contextlib.contextmanager
    def transaction(self):
        if self._tx:
            self._tx += 1
            try:
                yield
            finally:
                self._tx -= 1
            return
        with committer.lock(self.root):
            self._tx = 1
            try:
                yield
            finally:
                self._tx = 0

    def flush(self):
        return committer.commit(self.cfg, locked=bool(self._tx))

    def committed_ids(self):
        return committer._head_blobs(self.root)

    def content_id(self, text):
        return committer._blob_id(text)

    def note_time(self, rel):
        out = committer.git(self.root, "log", "-1", "--format=%cI", "--", rel, check=False).stdout.strip()
        return out or None

    def log(self, n=20):
        out = committer.git(self.root, "log", f"-{int(n)}", "--format=%H%x1f%cI%x1f%s%x1f%b%x1e", check=False).stdout
        rows = []
        for rec in filter(None, (r.strip("\n") for r in out.split("\x1e"))):
            cid, when, subject, body = (rec.split("\x1f") + ["", "", "", ""])[:4]
            rows.append({"id": cid, "time": when, "subject": subject, "body": body})
        return rows

    def revert(self, commit_id, actor="unknown", reason="undo"):
        sha, _ = committer.revert(self.cfg, commit_id, actor=actor, reason=reason)
        return sha
