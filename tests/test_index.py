"""The search index and embedder: stable ids, incremental embedding, keyword fallback,
hybrid scoring with explain, kind partitions, concurrent readers and a writer, rebuild."""
import hashlib
import http.server
import json
import os
import sqlite3
import threading

import pytest
from conftest import note, write

from jarvis import capture, curator, embedder, index, llm
from test_curator import UV, judge, stage

SYNONYMS = {"automobile": "car", "vehicle": "car", "purchase": "buy", "bought": "buy"}


def fake_embed(texts, timeout=60):
    """Deterministic bag-of-words vectors; listed synonyms share a dimension."""
    out = []
    for t in texts:
        v = [0.0] * index.DIM
        for w in t.lower().split():
            w = w.strip(".,:;!?()[]")
            w = SYNONYMS.get(w, w)
            if len(w) > 2:
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % index.DIM] += 1.0
        out.append(v if any(v) else [1.0] + [0.0] * (index.DIM - 1))
    return out


@pytest.fixture
def idx(vault, monkeypatch, tmp_path):
    calls = []

    def counting(texts, timeout=60):
        calls.append(list(texts))
        return fake_embed(texts, timeout)
    monkeypatch.setattr(index, "embed", counting)
    monkeypatch.setattr(index, "model_id", lambda timeout=2: "fake@0:1024")
    db = index.connect(str(tmp_path / "home" / "index.db"))
    index.ensure_model(db)
    return vault, db, calls


def put(vault, rel, text):
    write(os.path.join(vault.vault, rel), text)


def paths(hits):
    return [h["path"] for h in hits]


def test_rebuild_gives_the_same_ids_and_results(idx, tmp_path):
    vault, db, _ = idx
    for i, topic in enumerate(["postgres backups nightly", "trackpad bluetooth pairing", "uv python environments"]):
        put(vault, f"n{i}.md", note(f"n{i}", f"## First\n{topic} details here.\n\n## Second\nMore about {topic}.\n"))
    index.index(db, vault.vault)
    before_ids = sorted(i for (i,) in db.execute("SELECT id FROM chunks"))
    before = [paths(index.search(db, q)[0]) for q in ("postgres backups", "bluetooth trackpad", "python uv")]
    db.close()
    os.remove(str(tmp_path / "home" / "index.db"))
    db = index.connect(str(tmp_path / "home" / "index.db"))
    index.ensure_model(db)
    index.index(db, vault.vault)
    assert sorted(i for (i,) in db.execute("SELECT id FROM chunks")) == before_ids
    assert [paths(index.search(db, q)[0]) for q in ("postgres backups", "bluetooth trackpad", "python uv")] == before


def test_an_edit_re_embeds_only_the_changed_chunks(idx):
    vault, db, calls = idx
    body = "## Alpha\nalpha section text.\n\n## Beta\nbeta section text.\n\n## Gamma\ngamma section text.\n"
    put(vault, "doc.md", note("doc", body))
    index.index(db, vault.vault)
    calls.clear()
    put(vault, "doc.md", note("doc", body.replace("beta section text", "beta section rewritten")))
    os.utime(os.path.join(vault.vault, "doc.md"), (1, 1))  # a different mtime, whatever the clock resolution
    index.index(db, vault.vault)
    embedded = [t for batch in calls for t in batch]
    assert len(embedded) == 1 and "rewritten" in embedded[0]
    rows = db.execute("SELECT ord, heading, embedded FROM chunks WHERE path='doc.md' ORDER BY ord").fetchall()
    assert [r[1] for r in rows] == ["", "Alpha", "Beta", "Gamma"] and all(r[2] for r in rows)
    assert db.execute("SELECT count(*) FROM chunks_vec").fetchone()[0] == db.execute("SELECT count(*) FROM chunks").fetchone()[0]


def test_embedder_down_keeps_keyword_search_and_catches_up_later(idx, monkeypatch):
    vault, db, _ = idx

    def down(texts, timeout=60):
        raise embedder.EmbedError("ollama is down")
    monkeypatch.setattr(index, "embed", down)
    put(vault, "pg.md", note("pg", "Postgres backups run nightly at two.\n"))
    index.index(db, vault.vault)  # must not raise
    assert db.execute("SELECT count(*) FROM chunks WHERE embedded=0").fetchone()[0] > 0
    hits, used_vectors = index.search(db, "postgres backup")
    assert paths(hits) == ["pg.md"] and not used_vectors
    monkeypatch.setattr(index, "embed", fake_embed)
    index.index(db, vault.vault)  # nothing changed on disk: the missing vectors are made now
    assert db.execute("SELECT count(*) FROM chunks WHERE embedded=0").fetchone()[0] == 0
    assert index.search(db, "postgres backup")[1]


def test_keywords_are_stemmed_and_a_keyword_only_match_surfaces(idx, monkeypatch):
    vault, db, _ = idx
    put(vault, "ci.md", note("ci", "The test failed after two commits.\n"))
    for i in range(70):  # more notes than the vector pool, all closer to the query vector than ci.md
        put(vault, f"filler{i}.md", note(f"filler{i}", f"zebra umbrella filler number{i}\n"))
    index.index(db, vault.vault)
    monkeypatch.setattr(index, "embed", lambda texts, timeout=60: fake_embed(["zebra umbrella"]))
    hits, used_vectors = index.search(db, "failing tests commit", k=80, explain=True)
    ci = next(h for h in hits if h["path"] == "ci.md")  # "failing" matched "failed": stemming
    assert used_vectors and ci["explain"]["vec_rank"] is None and ci["explain"]["kw_rank"] == 0


def test_search_filters_scope_and_superseded_and_explains(idx):
    vault, db, _ = idx
    put(vault, "live.md", note("live", "Deploys go through the staging cluster first.\n"))
    put(vault, "old.md", note("old", "Deploys go through the staging cluster first, always.\n", "superseded_by: live\n"))
    put(vault, "other.md", note("other", "Deploys go through the staging cluster in project two.\n", "scope: project-two\n"))
    index.index(db, vault.vault)
    for fusion in index.FUSIONS:
        hits, _ = index.search(db, "deploys staging cluster", explain=True, fusion=fusion)
        assert paths(hits)[0] == "live.md" and not {"old.md", "other.md"} & set(paths(hits))
        e = hits[0]["explain"]
        assert e["fusion"] == fusion and e["vec_rank"] == 0 and e["kw_rank"] == 0 and 0 < e["semantic"] <= 1
    assert "other.md" in paths(index.search(db, "deploys staging cluster", scope="project-two")[0])
    assert "explain" not in index.search(db, "deploys staging cluster")[0][0]


def test_nearest_can_be_limited_to_note_kinds(idx):
    vault, db, _ = idx
    put(vault, "fact.md", note("fact", "The office printer is on the third floor.\n"))
    put(vault, "Claude/sessions/2026-01-01-claude-aaaaaaaa-p1.md", note("ep", "# Printer\nFixed the office printer on the third floor.\n"))
    index.index(db, vault.vault)
    qv = fake_embed(["office printer third floor"])[0]
    assert {r["kind"] for r in index.nearest(db, qv)} == {"note", "episode"}
    assert {r["kind"] for r in index.nearest(db, qv, kinds=("note",))} == {"note"}
    assert all(0 <= r["distance"] <= 2 for r in index.nearest(db, qv))


def test_an_old_schema_is_rebuilt_not_migrated(tmp_path, monkeypatch):
    p = str(tmp_path / "old.db")
    old = sqlite3.connect(p)
    old.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT); INSERT INTO meta VALUES ('schema_version','1');"
                      "CREATE TABLE notes (path TEXT PRIMARY KEY, superseded INT); INSERT INTO notes VALUES ('x.md', 0);"
                      "CREATE TABLE usage (name TEXT);")
    old.commit()
    old.close()
    db = index.connect(p)
    cols = [r[1] for r in db.execute("PRAGMA table_info(notes)")]
    assert "active" in cols and "superseded" not in cols and db.execute("SELECT count(*) FROM notes").fetchone()[0] == 0
    assert not db.execute("SELECT name FROM sqlite_master WHERE name='usage'").fetchone()


def test_readers_and_a_writer_at_once(idx, tmp_path):
    vault, db, _ = idx
    for i in range(30):
        put(vault, f"seed{i}.md", note(f"seed{i}", f"seed note number{i} about shared topic\n"))
    index.index(db, vault.vault)
    errors, stop = [], threading.Event()

    def reader():
        rdb = index.connect(str(tmp_path / "home" / "index.db"))
        try:
            while not stop.is_set():
                hits, _ = index.search(rdb, "shared topic note")
                assert hits
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))

    threads = [threading.Thread(target=reader) for _ in range(3)]
    for t in threads:
        t.start()
    try:
        for i in range(40):
            put(vault, f"new{i}.md", note(f"new{i}", f"new note number{i} about shared topic\n"))
            index.index(db, vault.vault)
    finally:
        stop.set()
        for t in threads:
            t.join()
    assert errors == [] and db.execute("SELECT count(*) FROM notes WHERE path LIKE 'new%'").fetchone()[0] == 40


# ---------------------------------------------------------------- embedder

@pytest.fixture
def ollama_stub():
    """A local stand-in for Ollama's /api/embed. `plan` is a list of statuses to answer with."""
    state = {"plan": [], "batches": []}

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            texts = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["input"]
            state["batches"].append(len(texts))
            status = state["plan"].pop(0) if state["plan"] else 200
            self.send_response(status)
            self.end_headers()
            if status == 200:
                self.wfile.write(json.dumps({"embeddings": [[1.0, 0.0, 0.0] for _ in texts]}).encode())

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{srv.server_address[1]}"
    yield state
    srv.shutdown()


def test_embedder_batches_and_retries(ollama_stub):
    e = embedder.OllamaEmbedder(url=ollama_stub["url"], dim=3, batch=4)
    assert len(e.embed([f"t{i}" for i in range(10)])) == 10 and ollama_stub["batches"] == [4, 4, 2]
    ollama_stub["batches"].clear()
    ollama_stub["plan"][:] = [503]  # one transient failure, then fine
    assert len(e.embed(["a", "b"], timeout=10)) == 2 and ollama_stub["batches"] == [2, 2]


def test_embedder_fails_fast_and_as_oserror(ollama_stub):
    e = embedder.OllamaEmbedder(url=ollama_stub["url"], dim=3)
    ollama_stub["plan"][:] = [404]  # a missing model is not retried
    with pytest.raises(OSError):
        e.embed(["a"], timeout=10)
    assert ollama_stub["batches"] == [1]
    with pytest.raises(embedder.EmbedError):
        e.embed(["a"], timeout=0)  # no budget: no request at all
    assert ollama_stub["batches"] == [1]
    with pytest.raises(embedder.EmbedError):
        embedder.OllamaEmbedder(url=ollama_stub["url"], dim=5, retries=0).embed(["a"], timeout=5)  # wrong size
    with pytest.raises(embedder.EmbedError):
        embedder.OllamaEmbedder(url="http://127.0.0.1:9", retries=0).embed(["a"], timeout=2)  # nothing listening


# ---------------------------------------------------------------- curator on the index

def test_curator_finds_a_paraphrase_with_no_shared_words(idx, tmp_path):
    vault, db, _ = idx
    put(vault, "memory/car.md", note("car", "Kush bought a car.\n"))
    put(vault, "memory/cats.md", note("cats", "Kush has two cats at home.\n"))
    text = "purchase automobile"
    assert curator.neighbours(vault, text, 3) == []  # no index yet at $JARVIS_HOME: word overlap finds nothing
    os.replace(str(tmp_path / "home" / "index.db"), os.path.join(os.environ["JARVIS_HOME"], "index.db")) \
        if str(tmp_path / "home") != os.environ["JARVIS_HOME"] else None
    index.index(db, vault.vault)
    got = curator.neighbours(vault, text, 3)
    assert [rel for _, rel in got] == ["memory/car.md"] and got[0][0] >= curator.VEC_SIM_MIN


def test_an_unparseable_judge_answer_defers_instead_of_adding(vault, tmp_path):
    write(os.path.join(vault.vault, "memory", "uv-envs.md"), note("uv-envs", "Kush uses uv for python envs.\n"))
    stage(vault, tmp_path, "s2", ["I use uv for python envs, honestly"], [UV])
    out = curator.run(vault, llm.Fake(lambda prompt: "I think these are the same, probably?"))
    assert out["deferred"] == 1 and out["applied"] == 0
    assert not os.path.exists(os.path.join(vault.vault, "memory", "prefers-uv.md"))
    assert len(capture.load("staged.jsonl", [])) == 1  # still staged
    assert curator.run(vault, judge("NOOP", "uv-envs"))["deferred"] == 0  # a later, well-formed answer resolves it


def test_a_refused_connection_falls_back_at_once():
    import time
    e = embedder.OllamaEmbedder(url="http://127.0.0.1:9", retries=2)
    t = time.monotonic()
    with pytest.raises(embedder.EmbedError):
        e.embed(["a"], timeout=5)
    assert time.monotonic() - t < 0.3  # no backoff: a down embedder must not delay keyword search
