"""Derived search index over the vault: vectors + keywords + link graph, in one SQLite file.

Rebuildable from the notes at any time and never backed up. The vault is the truth; this
file only makes it searchable. SQLite runs in WAL mode: one writer (the daemon's watcher)
and any number of readers (hooks, CLI, curator) at once.

What the design rests on:
- Chunk ids are a hash of (note path, heading, text), so a rebuild gives the same ids and
  an edited note re-embeds only the chunks that changed.
- Vectors are stored unit-length and compared by L2, which ranks exactly like cosine and
  is about twice as fast in sqlite-vec. Distances are reported as cosine distance.
- chunks_vec is partitioned by note kind, so "nearest notes" never scans raw exchanges
  (about 90% of all chunks).
- Keyword search stems words (FTS5 porter), so "failing tests" finds "the test failed".
- A search is one embedding call, one vector query and one keyword query; scoring happens
  in memory and `explain=True` shows every signal behind a hit.
- Embedding goes through jarvis/embedder.py (batched, retried). When it fails, notes are
  indexed for keywords, marked embedded=0 and retried on the next pass; search falls back
  to keywords.
"""
import hashlib
import inspect
import json
import math
import os
import re
import sqlite3
import struct
import subprocess

import sqlite_vec

from . import embedder, notes

DIM = 1024
QUERY_INSTRUCT = embedder.QUERY_INSTRUCT
MAX_CHUNK_CHARS = 1500
SKIP_DIRS = {".obsidian", ".trash", ".git", "node_modules"}
SKIP_FILES = {"MEMORY.md"}  # Claude Code's own index; not a memory
RRF_K = 60
SCOPE_BOOST = 1.25
POOL = 60               # candidates taken from each of the vector and keyword queries
EMBED_GROUP = 64        # chunks embedded per call while indexing (across notes)
EMBED_TIMEOUT = 120
FUSIONS = ("rrf", "additive")

EPISODE_DIRS = ("Claude/sessions/", "episodes/")  # session episode notes (episodes/ = benchmark copy)
TRANSCRIPTS = "transcripts/"                     # raw exchanges: derived, outside the vault
DECISION_DIRS = ("Claude/decisions/", "decisions/")  # decision logs (decisions/ = benchmark copy)

WIKILINK = re.compile(r"\[\[([^\]|#^]+)(?:[#^][^\]|]*)?(?:\|[^\]]*)?\]\]")
HEADING = re.compile(r"^(#{1,6})\s+(.*)$", re.M)

SCHEMA_VERSION = "2"
TABLES = ("chunks_vec", "chunks_fts", "links", "chunks", "notes", "usage")
# notes:  one row per file. kind: note | episode | exchange | decision (from its folder).
#         active = not superseded and not archived. paths: the folders a project note covers.
# chunks: the searchable pieces of a note, in order. embedded=0: vector still to be made.
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS notes (
    path TEXT PRIMARY KEY, name TEXT, kind TEXT, scope TEXT, rule INT, core INT, active INT,
    paths TEXT, description TEXT, mtime REAL);
CREATE INDEX IF NOT EXISTS notes_name ON notes(name);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY, path TEXT, ord INT, heading TEXT, text TEXT, embedded INT);
CREATE INDEX IF NOT EXISTS chunks_path ON chunks(path);
CREATE TABLE IF NOT EXISTS links (src TEXT, dst TEXT);
CREATE INDEX IF NOT EXISTS links_src ON links(src);
CREATE INDEX IF NOT EXISTS links_dst ON links(dst);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(title, heading, text, tokenize='porter unicode61');
"""  # chunks_vec is made by _ensure_vec, because its width follows the configured embedder's dim


# ---------------------------------------------------------------- database

def connect(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, timeout=10, check_same_thread=False)
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    db.enable_load_extension(False)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=10000")
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    if get_meta(db, "schema_version") != SCHEMA_VERSION:  # derived data: rebuild, don't migrate
        for t in TABLES:
            db.execute(f"DROP TABLE IF EXISTS {t}")
        db.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
    db.executescript(SCHEMA)
    db.commit()
    _ensure_vec(db, _configured_dim())
    return db


def _configured_dim():
    try:
        return embedder.default().dim
    except OSError:
        return DIM


def _ensure_vec(db, dim):
    """chunks_vec holds vectors of one width. A different dim drops the vectors and marks every
    chunk for re-embedding, instead of writing rows of the wrong width. A database from before
    this change has no 'dim' meta: it was built at DIM (1024)."""
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='chunks_vec'").fetchone()
    if exists and int(get_meta(db, "dim") or DIM) == dim:
        return
    if exists:
        db.execute("DROP TABLE chunks_vec")
    db.execute("UPDATE chunks SET embedded=0")
    db.execute(f"CREATE VIRTUAL TABLE chunks_vec USING vec0(kind TEXT PARTITION KEY, embedding float[{int(dim)}])")
    set_meta(db, "dim", str(int(dim)))
    db.commit()


def get_meta(db, key):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(db, key, value):
    db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
    db.commit()


def reset(db):
    """Drop all derived rows (used when the embedding model changes, or for a full rebuild)."""
    for t in ("notes", "chunks", "links", "chunks_fts", "chunks_vec"):
        db.execute(f"DELETE FROM {t}")
    db.commit()


# --------------------------------------------------------------- embedding

def embed(texts, timeout=60, purpose="document"):
    """Vectors for `texts` from the configured embedder. purpose: "query" for a search, "document"
    for anything stored or compared with stored text. Raises OSError when unavailable."""
    return embedder.default().embed(texts, timeout=timeout, purpose=purpose)


def embed_with(fn, texts, timeout, purpose):
    """Call an embed function with the purpose when it takes one. Older embedders and test fakes
    take (texts, timeout) only; they get what they got before this parameter existed: queries
    with the configured embedder's query prefix in front, documents unchanged."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    if "purpose" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(texts, timeout=timeout, purpose=purpose)
    if purpose == "query":
        try:
            prefix = embedder.default().query_prefix
        except OSError:
            prefix = QUERY_INSTRUCT
        texts = [prefix + t for t in texts]
    return fn(texts, timeout=timeout)


def model_id(timeout=2):
    return embedder.default().model_id(timeout=timeout)


def ensure_model(db):
    """Vectors from different models are incomparable: rebuild on a change.
    -> the warning to surface, or None."""
    current = model_id()
    if current is None:
        return "embedding model unreachable (Ollama down?): keyword search only"
    stored = get_meta(db, "model")
    if stored != current:
        reset(db)
        set_meta(db, "model", current)
        return f"index rebuilt for {current}" if stored else None
    return None


def pack(vec):
    """A vector as sqlite-vec bytes, scaled to unit length (so L2 ranks like cosine)."""
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return struct.pack(f"{len(vec)}f", *(x / norm for x in vec))


def chunk_id(rel, heading, text, nth=0):
    """Stable across rebuilds: the same piece of the same note always gets the same id.
    `nth` separates identical pieces inside one note. 63 bits, a valid SQLite rowid."""
    digest = hashlib.sha256("\0".join((rel, heading, text, str(nth))).encode("utf-8", "replace")).digest()
    return int.from_bytes(digest[:8], "big") >> 1


# ---------------------------------------------------------------- parsing

def note_name(rel):
    """Obsidian resolves [[links]] by file stem, case-insensitively."""
    return os.path.splitext(os.path.basename(rel))[0].lower()


def kind_of(rel):
    if rel.startswith(TRANSCRIPTS):
        return "exchange"
    if rel.startswith(EPISODE_DIRS):
        return "episode"
    if rel.startswith(DECISION_DIRS):
        return "decision"
    return "note"


def parse(text, rel):
    """-> (title, row fields dict, [(heading, chunk)], link targets)."""
    m = notes.meta(text) or {}
    _, body, _ = notes.split(text)
    title = os.path.splitext(os.path.basename(rel))[0]
    desc = str(m.get("description") or "")
    paths = m.get("paths") if isinstance(m.get("paths"), list) else []
    row = {
        "name": str(m.get("name") or title).lower(),
        "description": desc,
        "rule": int(notes.flag(text, "rule")),
        "core": int(notes.flag(text, "core")),
        "scope": str(m["scope"]).lower() if m.get("scope") else None,
        # plain paths are resolved on this machine; "device:/path" entries are kept as written
        "paths": json.dumps([str(p) if re.match(r"^[A-Za-z0-9_.-]+:/", str(p))
                             else os.path.realpath(os.path.expanduser(str(p))) for p in paths]) if paths else None,
        "kind": kind_of(rel),
        "active": int(not m.get("superseded_by") and not rel.startswith("archive/")),
    }
    links = {t.strip().split("/")[-1].lower() for t in WIKILINK.findall(body)} - {row["name"]}
    sections, last, heading = [], 0, ""
    for h in HEADING.finditer(body):
        sections.append((heading, body[last:h.start()]))
        heading, last = h.group(2).strip(), h.end()
    sections.append((heading, body[last:]))
    chunks = [(hd, piece) for hd, b in sections for piece in split_long(b.strip()) if piece]
    if desc:
        chunks.insert(0, ("", desc))
    return title, row, chunks, links


def split_long(text):
    if len(text) <= MAX_CHUNK_CHARS:
        return [text]
    pieces, cur = [], ""
    for para in re.split(r"\n\s*\n", text):
        if cur and len(cur) + len(para) > MAX_CHUNK_CHARS:
            pieces.append(cur)
            cur = ""
        cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        pieces.append(cur)
    return [p[i:i + MAX_CHUNK_CHARS] for p in pieces for i in range(0, len(p), MAX_CHUNK_CHARS)]


# ---------------------------------------------------------------- indexing

def vault_files(vault):
    """rel path -> abs path for every note inside the vault. Symlinks are not
    followed, so nothing outside the vault can leak into the index. In a git vault,
    gitignored paths (e.g. the Jarvis source folder) are not memory and are skipped."""
    if os.path.isdir(os.path.join(vault, ".git")):
        r = subprocess.run(["git", "--no-optional-locks", "-C", vault, "ls-files", "-z", "--cached", "--others",
                            "--exclude-standard"], capture_output=True, text=True)
        if r.returncode == 0:
            files = {}
            for rel in filter(None, r.stdout.split("\0")):
                p = os.path.join(vault, rel)
                if (rel.endswith(".md") and os.path.basename(rel) not in SKIP_FILES and not os.path.islink(p)
                        and os.path.exists(p) and not any(part.startswith(".") for part in rel.split("/"))):
                    files[rel] = p
            return files
    files = {}
    for root, dirs, names in os.walk(vault, followlinks=False):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for n in names:
            p = os.path.join(root, n)
            if n.endswith(".md") and n not in SKIP_FILES and not os.path.islink(p):
                files[os.path.relpath(p, vault)] = p
    return files


def derived_root():
    """Where raw exchange files live (rebuilt from transcripts by jarvis/episodes.py)."""
    from . import config
    return os.path.join(config.home(), "derived")


def abspath(vault, rel):
    """A note in the vault, or a raw exchange under the derived root."""
    p = os.path.join(vault, rel)
    if os.path.exists(p) or not rel.startswith(TRANSCRIPTS):
        return p
    return os.path.join(derived_root(), rel)


def derived_files(vault, root=None):
    """rel -> abs for raw exchange files not already inside the vault."""
    base = os.path.join(root or derived_root(), TRANSCRIPTS.rstrip("/"))
    out = {}
    for root, _dirs, names in os.walk(base):
        for n in names:
            if n.endswith(".md"):
                rel = TRANSCRIPTS + os.path.relpath(os.path.join(root, n), base)
                if not os.path.exists(os.path.join(vault, rel)):
                    out[rel] = os.path.join(root, n)
    return out


def drop_note(db, rel):
    ids = [(i,) for (i,) in db.execute("SELECT id FROM chunks WHERE path=?", (rel,))]
    db.executemany("DELETE FROM chunks_vec WHERE rowid=?", ids)
    db.executemany("DELETE FROM chunks_fts WHERE rowid=?", ids)
    for t, col in (("chunks", "path"), ("links", "src"), ("notes", "path")):
        db.execute(f"DELETE FROM {t} WHERE {col}=?", (rel,))


def _plan(db, rel, path, use_vectors):
    """Read one note and work out what changed: which chunks need a vector."""
    raw = open(path, encoding="utf-8", errors="replace").read()
    title, row, chunks, links = parse(raw, rel)
    have = dict(db.execute("SELECT id, embedded FROM chunks WHERE path=?", (rel,)))
    seen, pieces = {}, []
    for heading, text in chunks:
        nth = seen[(heading, text)] = seen.get((heading, text), -1) + 1
        pieces.append((chunk_id(rel, heading, text, nth), heading, text))
    todo = [p for p in pieces if not have.get(p[0])] if use_vectors else []
    return {"rel": rel, "title": title, "row": dict(row, path=rel, mtime=os.stat(path).st_mtime),
            "pieces": pieces, "have": have, "links": links, "todo": todo,
            "texts": [f"{title}\n{h}\n{t}".strip() for _, h, t in todo]}


def _write(db, plan, vectors):
    """Apply one note's plan. Unchanged chunks keep their rows and vectors."""
    rel, have, kind = plan["rel"], plan["have"], plan["row"]["kind"]
    ids = {p[0] for p in plan["pieces"]}
    gone = [(i,) for i in have if i not in ids]
    db.executemany("DELETE FROM chunks_vec WHERE rowid=?", gone)
    db.executemany("DELETE FROM chunks_fts WHERE rowid=?", gone)
    db.executemany("DELETE FROM chunks WHERE id=?", gone)
    vec_of = {p[0]: v for p, v in zip(plan["todo"], vectors)} if vectors else {}
    for n, (cid, heading, text) in enumerate(plan["pieces"]):
        if cid in have:
            db.execute("UPDATE chunks SET ord=? WHERE id=?", (n, cid))
        else:
            db.execute("INSERT INTO chunks VALUES (?,?,?,?,?,0)", (cid, rel, n, heading, text))
            db.execute("INSERT INTO chunks_fts (rowid, title, heading, text) VALUES (?,?,?,?)",
                       (cid, plan["title"], heading, text))
        if cid in vec_of:
            db.execute("INSERT INTO chunks_vec (rowid, kind, embedding) VALUES (?,?,?)", (cid, kind, pack(vec_of[cid])))
            db.execute("UPDATE chunks SET embedded=1 WHERE id=?", (cid,))
    db.execute("INSERT OR REPLACE INTO notes VALUES (:path,:name,:kind,:scope,:rule,:core,:active,:paths,"
               ":description,:mtime)", plan["row"])
    db.execute("DELETE FROM links WHERE src=?", (rel,))
    db.executemany("INSERT INTO links VALUES (?,?)", [(rel, d) for d in plan["links"]])
    db.commit()  # per note: an interrupted reindex keeps what it finished


def index_note(db, rel, path, use_vectors):
    plan = _plan(db, rel, path, use_vectors)
    _write(db, plan, embed(plan["texts"], timeout=EMBED_TIMEOUT) if plan["texts"] else None)


def index(db, vault, use_vectors=True, embed_fn=None, derived=None):
    """Incremental reindex. Chunks are embedded EMBED_GROUP at a time across notes. If the
    embedder fails, the rest of this pass is indexed for keywords only and the missing
    vectors are made on a later pass. -> {"indexed": n, "removed": n}.
    `embed_fn`/`derived` let an Index adapter pass its own embedder and derived root."""
    embed_fn = embed_fn or embed
    files = {**derived_files(vault, derived), **vault_files(vault)}
    known = dict(db.execute("SELECT path, mtime FROM notes"))
    pending = {p for (p,) in db.execute("SELECT DISTINCT path FROM chunks WHERE embedded=0")} if use_vectors else set()
    changed = [r for r, p in files.items() if known.get(r) != os.stat(p).st_mtime or r in pending]
    removed = [r for r in known if r not in files]
    for rel in removed:
        drop_note(db, rel)
    db.commit()
    state = {"vectors": use_vectors}
    group = []

    def flush():
        texts = [t for plan in group for t in plan["texts"]]
        vectors = None
        if texts and state["vectors"]:
            try:
                vectors = embed_with(embed_fn, texts, EMBED_TIMEOUT, "document")
            except OSError:
                state["vectors"] = False
        at = 0
        for plan in group:
            n = len(plan["todo"])
            _write(db, plan, vectors[at:at + n] if vectors else None)
            at += n
        group.clear()

    for rel in changed:
        try:
            group.append(_plan(db, rel, files[rel], state["vectors"]))
        except OSError:
            continue  # deleted or unreadable since it was listed: picked up on the next pass
        if sum(len(plan["todo"]) for plan in group) >= EMBED_GROUP:
            flush()
    flush()
    return {"indexed": len(changed), "removed": len(removed)}


# ----------------------------------------------------------------- search

def scope_for(db, cwd):
    """The project note whose `paths` contain cwd (longest match), or None."""
    if not cwd:
        return None
    from .client import device_id
    from .core.scope import path_for
    cwd, here = os.path.realpath(cwd), device_id()
    best, best_len = None, -1
    for name, paths in db.execute("SELECT name, paths FROM notes WHERE paths IS NOT NULL"):
        for p in filter(None, (path_for(e, here) for e in json.loads(paths))):
            if (cwd == p or cwd.startswith(p.rstrip("/") + "/")) and len(p) > best_len:
                best, best_len = name, len(p)
    return best


def fts_query(query):
    return " OR ".join(f'"{w}"' for w in re.findall(r"\w+", query.lower()) if len(w) > 2)


COLUMNS = "c.id, c.path, c.heading, c.text, n.name, n.scope, n.kind"
KEYS = ("id", "path", "heading", "text", "name", "scope", "kind")


def _kinds(kinds, column):
    return (f" AND {column} IN ({','.join('?' * len(kinds))})", list(kinds)) if kinds else ("", [])


def nearest(db, qvec, k=POOL, kinds=None):
    """The k chunks closest to a query vector, closest first, from active notes only.
    `distance` is cosine distance (0 = same direction). `kinds` limits the search to those
    note kinds, which also skips their partitions entirely."""
    where, args = _kinds(kinds, "kind")
    rows = db.execute(
        f"SELECT {COLUMNS}, v.distance FROM (SELECT rowid, distance FROM chunks_vec "
        f"WHERE embedding MATCH ? AND k = ?{where}) v JOIN chunks c ON c.id = v.rowid "
        "JOIN notes n ON n.path = c.path WHERE n.active = 1 ORDER BY v.distance, c.id", [pack(qvec), k] + args).fetchall()
    return [dict(zip(KEYS, r[:-1]), distance=r[-1] * r[-1] / 2) for r in rows]


def keyword(db, query, limit=POOL, kinds=None):
    """Chunks matching any word of the query (stemmed), best BM25 first, active notes only.
    `bm25` is positive, higher is better."""
    fq = fts_query(query)
    if not fq:
        return []
    where, args = _kinds(kinds, "n.kind")
    rows = db.execute(
        f"SELECT {COLUMNS}, -bm25(chunks_fts) FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
        f"JOIN notes n ON n.path = c.path WHERE chunks_fts MATCH ? AND n.active = 1{where} "
        "ORDER BY bm25(chunks_fts), c.id LIMIT ?", [fq] + args + [limit]).fetchall()
    return [dict(zip(KEYS, r[:-1]), bm25=r[-1]) for r in rows]


def fusion_mode():
    """rrf (default): reciprocal rank fusion of the two lists. additive: mem0-style sum of
    semantic similarity and normalised keyword score, except that a keyword-only match can
    still surface. Set JARVIS_FUSION or config.json "fusion"."""
    from . import config
    try:
        mode = os.environ.get("JARVIS_FUSION") or config.raw().get("fusion") or "rrf"
    except Exception:  # noqa: BLE001
        mode = "rrf"
    return mode if mode in FUSIONS else "rrf"


def search(db, query, k=5, scope=None, embed_timeout=5, exclude=(), explain=False, fusion=None, kinds=None,
           embed_fn=None):
    """Hybrid search, one hit per note. Superseded/archived notes and notes scoped to another
    project are left out; the current scope is boosted. With explain=True each hit carries
    the signals behind its score. -> (results, used_vectors)."""
    fusion = fusion or fusion_mode()
    cands, used_vectors = {}, False
    try:
        qvec = embed_with(embed_fn or embed, [query], embed_timeout, "query")[0]
        vec_rows = nearest(db, qvec, POOL, kinds)
        used_vectors = True
    except (OSError, sqlite3.Error):
        vec_rows = []  # over budget, embedder down, or a vector table that can't answer: keywords still work
    kw_rows = keyword(db, query, POOL, kinds)
    eligible = lambda r: r["name"] not in exclude and not (r["scope"] and r["scope"] != scope)  # noqa: E731
    for rank, r in enumerate(filter(eligible, vec_rows)):
        cands[r["id"]] = dict(r, vec_rank=rank)
    kw_rows = list(filter(eligible, kw_rows))
    kw_max = max((r["bm25"] for r in kw_rows), default=0) or 1.0
    for rank, r in enumerate(kw_rows):
        cands.setdefault(r["id"], dict(r)).update(kw_rank=rank, bm25=r["bm25"])
    for c in cands.values():
        semantic = max(0.0, 1 - c["distance"]) if "distance" in c else None
        kw = c["bm25"] / kw_max if "bm25" in c else None
        if fusion == "additive":
            signals = [x for x in (semantic, kw) if x is not None]
            base = sum(signals) / (2 if used_vectors and kw_rows else 1)
        else:
            base = sum(1 / (RRF_K + c[key]) for key in ("vec_rank", "kw_rank") if key in c)
        boost = SCOPE_BOOST if scope and c["scope"] == scope else 1
        c["score"] = base * boost
        c["explain"] = {"fusion": fusion, "semantic": semantic, "vec_rank": c.get("vec_rank"),
                        "keyword": kw, "bm25": c.get("bm25"), "kw_rank": c.get("kw_rank"), "scope_boost": boost}
    best = {}
    for c in sorted(cands.values(), key=lambda c: (-c["score"], c["id"])):
        if c["path"] in best:
            continue
        hit = {"path": c["path"], "name": c["name"], "kind": c["kind"], "heading": c["heading"], "text": c["text"],
               "score": round(c["score"], 4), "distance": round(c["distance"], 3) if "distance" in c else None}
        if explain:
            hit["explain"] = c["explain"]
        best[c["path"]] = hit
        if len(best) >= k:
            break
    links = related_many(db, list(best))
    for path, hit in best.items():
        hit["related"] = links[path]
    return list(best.values()), used_vectors


def neighbours(db, text, k=12, kinds=("note",), timeout=10, embed_fn=None):
    """Active notes whose content is closest in meaning to `text` -> [(similarity, path)],
    best first, one entry per note. Raises OSError when the embedder is unavailable."""
    best = {}
    # a note compared with stored notes: document to document, so both sides are embedded alike
    for r in nearest(db, embed_with(embed_fn or embed, [text[:2000]], timeout, "document")[0], k * 4, kinds):
        best.setdefault(r["path"], 1 - r["distance"])
    return sorted(((s, p) for p, s in best.items()), key=lambda x: (-x[0], x[1]))[:k]


def related_many(db, paths):
    """One hop across the link graph for each path: outgoing [[links]] and backlinks."""
    out = {p: set() for p in paths}
    if not paths:
        return out
    marks = ",".join("?" * len(paths))
    for src, dst in db.execute(f"SELECT l.src, n.path FROM links l JOIN notes n ON n.name = l.dst "
                               f"WHERE l.src IN ({marks})", paths):
        out[src].add(dst)
    for dst, src in db.execute(f"SELECT n.path, l.src FROM notes n JOIN links l ON l.dst = n.name "
                               f"WHERE n.path IN ({marks})", paths):
        out[dst].add(src)
    return {p: sorted(v - {p}) for p, v in out.items()}


def related(db, rel):
    return related_many(db, [rel])[rel]
