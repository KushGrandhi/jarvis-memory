"""The gateway embedder: any OpenAI-compatible /v1/embeddings server, configured by name only.

A fake server stands in for the gateway, so no paid provider is called.
"""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from jarvis import config, embedder, index


class FakeGateway:
    """Serves /v1/embeddings. `mode` picks the behaviour for the next request."""

    def __init__(self, dim):
        self.dim, self.mode, self.seen_auth, self.bodies = dim, "ok", [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep test output quiet
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen_auth.append(self.headers.get("Authorization"))
                outer.bodies.append(body)
                if outer.mode == "429once":
                    outer.mode = "ok"
                    self.send_response(429)
                    self.end_headers()
                    return
                if outer.mode == "http500":
                    self.send_response(500)
                    self.end_headers()
                    return
                if outer.mode == "badjson":
                    payload = b"not json"
                else:
                    width = outer.dim + 1 if outer.mode == "wrongdim" else outer.dim
                    data = [{"index": i, "embedding": [float(len(t) % 7 + j + 1) for j in range(width)]}
                            for i, t in enumerate(body["input"])]
                    payload = json.dumps({"object": "list", "data": data, "model": body["model"]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def gateway():
    server = FakeGateway(dim=8)
    yield server
    server.close()


def use_config(monkeypatch, embedder_conf, **extra):
    monkeypatch.setattr(config, "raw", lambda: {"embedder": embedder_conf, **extra})


def gateway_conf(url, dim=8, **extra):
    return {"provider": "gateway", "url": url, "model": "test-embed", "dim": dim,
            "api_key_env": "JARVIS_TEST_GATEWAY_KEY", **extra}


def closed_port_url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


def make_vault(root):
    notes = root / "vault" / "Claude" / "home"
    notes.mkdir(parents=True)
    (notes / "bike.md").write_text("# Bike\n\nI bought a red bicycle named Comet for my commute.\n")
    (notes / "soup.md").write_text("# Soup\n\nLentil soup with onion and carrots.\n")
    (root / "derived").mkdir()
    return str(root / "vault"), str(root / "derived")


def test_sends_key_from_env_and_returns_vectors(monkeypatch, gateway):
    monkeypatch.setenv("JARVIS_TEST_GATEWAY_KEY", "sk-test-123")
    use_config(monkeypatch, gateway_conf(gateway.url))
    vectors = embedder.default().embed(["one", "two"], timeout=10)
    assert len(vectors) == 2 and all(len(v) == 8 for v in vectors)
    assert gateway.seen_auth[-1] == "Bearer sk-test-123"


def test_http_error_is_embed_error_and_hides_key(monkeypatch, gateway):
    monkeypatch.setenv("JARVIS_TEST_GATEWAY_KEY", "sk-test-secret")
    use_config(monkeypatch, gateway_conf(gateway.url))
    gateway.mode = "http500"
    with pytest.raises(embedder.EmbedError) as err:
        embedder.default().embed(["x"], timeout=5)
    assert "HTTP 500" in str(err.value)
    assert "sk-test-secret" not in str(err.value)


def test_bad_json_and_wrong_dim_are_embed_errors(monkeypatch, gateway):
    use_config(monkeypatch, gateway_conf(gateway.url))
    for mode in ("badjson", "wrongdim"):
        gateway.mode = mode
        with pytest.raises(embedder.EmbedError):
            embedder.default().embed(["x"], timeout=5)


def test_unreachable_gateway_gives_no_model_id_and_keyword_search(monkeypatch, tmp_path):
    use_config(monkeypatch, gateway_conf(closed_port_url()))
    assert embedder.default().model_id(timeout=1) is None
    vault, derived = make_vault(tmp_path)
    db = index.connect(str(tmp_path / "index.db"))
    index.index(db, vault, use_vectors=False, derived=derived)
    hits, used_vectors = index.search(db, "red bicycle", k=3, embed_timeout=1)
    assert not used_vectors
    assert hits and hits[0]["name"] == "bike"


def test_invalid_config_raises_embed_error_and_search_survives(monkeypatch, tmp_path):
    use_config(monkeypatch, {"provider": "nope", "url": "x"})
    with pytest.raises(embedder.EmbedError):
        embedder.default()
    vault, derived = make_vault(tmp_path)
    db = index.connect(str(tmp_path / "index.db"))
    index.index(db, vault, use_vectors=False, derived=derived)
    hits, used_vectors = index.search(db, "lentil soup", k=3, embed_timeout=1)
    assert not used_vectors and hits and hits[0]["name"] == "soup"


def test_unknown_key_for_provider_is_embed_error(monkeypatch):
    use_config(monkeypatch, {"provider": "ollama", "api_key_env": "X"})  # ollama takes no api key
    with pytest.raises(embedder.EmbedError):
        embedder.default()


def test_dim_change_recreates_vectors_and_marks_chunks(monkeypatch, gateway, tmp_path):
    monkeypatch.setenv("JARVIS_TEST_GATEWAY_KEY", "sk-test-dim")
    use_config(monkeypatch, gateway_conf(gateway.url, dim=8))
    vault, derived = make_vault(tmp_path)
    db = index.connect(str(tmp_path / "index.db"))
    index.index(db, vault, use_vectors=True, derived=derived)
    assert db.execute("SELECT COUNT(*) FROM chunks WHERE embedded=1").fetchone()[0] > 0
    db.close()

    use_config(monkeypatch, gateway_conf(gateway.url, dim=16))
    gateway.dim = 16
    db = index.connect(str(tmp_path / "index.db"))  # width changed: vector table is rebuilt
    assert index.get_meta(db, "dim") == "16"
    assert db.execute("SELECT COUNT(*) FROM chunks WHERE embedded=1").fetchone()[0] == 0
    index.index(db, vault, use_vectors=True, derived=derived)
    hits, used_vectors = index.search(db, "red bicycle", k=3, embed_timeout=5)
    assert used_vectors and hits[0]["name"] == "bike"


def test_key_never_reaches_index_metadata(monkeypatch, gateway, tmp_path):
    secret = "sk-test-never-store-me"
    monkeypatch.setenv("JARVIS_TEST_GATEWAY_KEY", secret)
    use_config(monkeypatch, gateway_conf(gateway.url))
    vault, derived = make_vault(tmp_path)
    db_path = tmp_path / "index.db"
    db = index.connect(str(db_path))
    index.index(db, vault, use_vectors=True, derived=derived)
    assert index.ensure_model(db) is None  # model check runs; the probe succeeds against the fake gateway
    db.close()
    assert secret.encode() not in db_path.read_bytes()


def test_query_and_document_get_their_own_options_and_dimensions(monkeypatch, gateway):
    use_config(monkeypatch, gateway_conf(gateway.url, query_prefix="Find: ",
                                         query_options={"task_type": "RETRIEVAL_QUERY"},
                                         document_options={"task_type": "RETRIEVAL_DOCUMENT"}))
    e = embedder.default()
    e.embed(["a note"], timeout=5)                   # documents are the default purpose
    e.embed(["comet"], timeout=5, purpose="query")
    doc, query = gateway.bodies[-2], gateway.bodies[-1]
    assert doc["task_type"] == "RETRIEVAL_DOCUMENT" and doc["input"] == ["a note"] and doc["dimensions"] == 8
    assert query["task_type"] == "RETRIEVAL_QUERY" and query["input"] == ["Find: comet"]


def test_search_embeds_the_query_as_a_query(monkeypatch, gateway, tmp_path):
    use_config(monkeypatch, gateway_conf(gateway.url, query_options={"task_type": "RETRIEVAL_QUERY"},
                                         document_options={"task_type": "RETRIEVAL_DOCUMENT"}))
    vault, derived = make_vault(tmp_path)
    db = index.connect(str(tmp_path / "index.db"))
    index.index(db, vault, use_vectors=True, derived=derived)
    assert all(b["task_type"] == "RETRIEVAL_DOCUMENT" for b in gateway.bodies)  # indexing: documents only
    index.search(db, "red bicycle", k=3, embed_timeout=5)
    assert gateway.bodies[-1]["task_type"] == "RETRIEVAL_QUERY" and gateway.bodies[-1]["input"] == ["red bicycle"]


def test_old_style_embed_function_still_works(monkeypatch, tmp_path):
    """An embedder that takes only (texts, timeout) gets what it got before `purpose` existed:
    queries with the query prefix in front, documents unchanged."""
    use_config(monkeypatch, {"provider": "nope"})  # unusable config: the default qwen instruction is used
    calls = []

    def old(texts, timeout=60):
        calls.append(texts)
        return [[1.0] + [0.0] * (index.DIM - 1) for _ in texts]

    index.embed_with(old, ["q"], 5, "query")
    index.embed_with(old, ["d"], 5, "document")
    assert calls == [[index.QUERY_INSTRUCT + "q"], ["d"]]


def test_429_is_retried(monkeypatch, gateway):
    use_config(monkeypatch, gateway_conf(gateway.url))
    gateway.mode = "429once"
    assert len(embedder.default().embed(["x"], timeout=10)) == 1
    assert len(gateway.bodies) == 2


def test_model_id_changes_with_dims_and_document_options(monkeypatch, gateway):
    use_config(monkeypatch, gateway_conf(gateway.url, document_options={"task_type": "RETRIEVAL_DOCUMENT"}))
    a = embedder.default().model_id(timeout=5)
    use_config(monkeypatch, gateway_conf(gateway.url))
    b = embedder.default().model_id(timeout=5)
    use_config(monkeypatch, gateway_conf(gateway.url, query_options={"task_type": "RETRIEVAL_QUERY"}))
    c = embedder.default().model_id(timeout=5)
    assert a and b and a != b      # document options change stored vectors: new id
    assert b == c                  # query options don't: same id, no rebuild
