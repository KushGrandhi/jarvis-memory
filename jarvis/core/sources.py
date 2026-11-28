"""Source verification, pure: which evidence may back a core or rule note.

`typed_index(digest)` is passed in (a BlobStore's typed_index): this module never reads a blob."""
import re

from . import notes

SOURCE_REF = re.compile(r"^sha256:([0-9a-f]{64})#(\S+)$")


def verify(text, typed_index):
    """-> (ok, reason, sessions). Every source ref must resolve to a Kush-typed entry."""
    refs = (notes.meta(text) or {}).get("sources") or []
    if not isinstance(refs, list) or not refs:
        return False, "no sources", set()
    sessions = set()
    for ref in refs:
        m = SOURCE_REF.match(str(ref))
        if not m:
            return False, f"malformed source {ref!r}", set()
        index = typed_index(m.group(1))
        if index is None:
            return False, f"missing or corrupt blob {m.group(1)[:8]}", set()
        hit = index.get(m.group(2))
        if hit is None:
            return False, f"{m.group(2)} is not Kush-typed", set()
        sessions.add(hit[0])
    return True, f"{len(refs)} source(s), {len(sessions)} session(s)", sessions


def quote(text, typed_index, limit=200):
    """The first verified Kush quote behind a note, so a rule shows its own evidence."""
    for ref in (notes.meta(text) or {}).get("sources") or []:
        m = SOURCE_REF.match(str(ref))
        hit = m and (typed_index(m.group(1)) or {}).get(m.group(2))
        if hit:
            q = " ".join(hit[1].split())
            return q if len(q) <= limit else q[:limit] + "…"
    return ""
