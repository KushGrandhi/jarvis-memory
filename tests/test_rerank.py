"""LLM reranking of explicit searches: off by default, reorders when configured, never breaks search."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from jarvis import config, rerank

HITS = [{"path": f"n{i}.md", "text": f"passage {i}"} for i in range(1, 6)]


def set_config(conf):
    os.makedirs(config.home(), exist_ok=True)
    p = os.path.join(config.home(), "config.json")
    c = json.load(open(p)) if os.path.exists(p) else {}
    c["rerank"] = conf
    json.dump(c, open(p, "w"))


def test_parse():
    assert rerank.parse("[3, 1, 2]", 3) == [3, 1, 2]
    assert rerank.parse("sure: [2, 2, 9]", 3) == [2, 1, 3]  # duplicates and out-of-range dropped, missing appended
    assert rerank.parse("no list", 3) is None


def test_off_without_config(vault):
    assert rerank.settings() is None
    assert rerank.pool_size(5, rerank.settings()) == 5
    assert rerank.rerank("q", HITS, 2) == (HITS[:2], False)


def test_disabled_flag(vault):
    set_config({"model": "m", "enabled": False})
    assert rerank.settings() is None


def test_reorders_and_cuts_to_k(vault):
    seen = []
    out, done = rerank.rerank("q?", HITS, 2, complete=lambda p: seen.append(p) or "[5, 4, 3, 2, 1]")
    assert done and [h["path"] for h in out] == ["n5.md", "n4.md"]
    assert "Question: q?" in seen[0] and "[5] (n5.md) passage 5" in seen[0]


@pytest.mark.parametrize("answer", ["garbage", RuntimeError("down")])
def test_failure_keeps_search_order(vault, answer):
    def complete(_):
        if isinstance(answer, Exception):
            raise answer
        return answer
    assert rerank.rerank("q", HITS, 3, complete=complete) == (HITS[:3], False)


class Fake(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.calls.append((self.path, self.headers.get("Authorization"), body))
        out = {"choices": [{"message": {"content": "[5, 4, 3, 2, 1]"}}]}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def test_calls_the_configured_endpoint(vault, tmp_path):
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    key = tmp_path / "key"
    key.write_text("sekrit\n")
    set_config({"url": f"http://127.0.0.1:{srv.server_port}/v1", "model": "fast", "api_key_file": str(key),
                "top_n": 10})
    try:
        assert rerank.pool_size(3, rerank.settings()) == 10
        out, done = rerank.rerank("q", HITS, 2)
    finally:
        srv.shutdown()
    path, auth, body = Fake.calls[-1]
    assert done and [h["path"] for h in out] == ["n5.md", "n4.md"]
    assert path == "/v1/chat/completions" and auth == "Bearer sekrit" and body["model"] == "fast"


def test_bad_top_n_and_timeout_never_break_search(vault):
    set_config({"model": "m", "top_n": "twenty", "timeout": "soon"})
    assert rerank.pool_size(5, rerank.settings()) == 5
    assert rerank._timeout(rerank.settings()) == 20.0


def test_hard_deadline(vault):
    import time
    set_config({"model": "m", "timeout": 0.3})
    t = time.time()
    out = rerank.rerank("q", HITS, 2, complete=lambda p: time.sleep(5) or "[2, 1]")
    assert out == (HITS[:2], False) and time.time() - t < 2


def test_mcp_search_runs_off_the_event_loop():
    """FastMCP runs sync tools on the event loop: a slow rerank there would freeze the server."""
    import inspect
    src = inspect.getsource(__import__("jarvis.api", fromlist=["x"]).create_app)
    assert "async def search_memory" in src and "run_in_threadpool(_hits" in src
