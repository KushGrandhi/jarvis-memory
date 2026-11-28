"""Model backends: switching model is a config change; a failing primary falls back."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from jarvis import llm


class Down:
    name, degraded = "down", False

    def complete(self, prompt, schema=None):
        raise llm.LLMError("down")


def test_default_is_haiku_and_backends_are_config():
    assert llm.from_config({}).name == "claude:haiku"
    assert llm.from_config({"backend": "ollama", "model": "qwen3:8b"}).name == "ollama:qwen3:8b"
    b = llm.from_config({"backend": "openai", "model": "m", "url": "http://x/v1"})
    assert b.name == "openai:m" and b.degraded  # untrusted until configured otherwise
    assert not llm.from_config({"backend": "openai", "model": "m", "degraded": False}).degraded
    with pytest.raises(ValueError, match="own fallback"):
        llm.from_config({"fallback": [{"backend": "ollama", "fallback": [{"backend": "ollama"}]}]})
    with pytest.raises(ValueError):
        llm.from_config({"backend": "nope"})


def test_fallback_chain_from_config():
    b = llm.from_config({"backend": "claude", "fallback": [{"backend": "ollama"}]})
    assert isinstance(b, llm.Chain) and b.name == "claude:haiku" and not b.degraded


def test_chain_falls_back_and_stays_degraded():
    local = llm.Fake(lambda p: {"ok": 1}, degraded=True, name="local")
    c = llm.Chain([Down(), local])
    assert json.loads(c.complete("x")) == {"ok": 1}
    assert c.degraded and c.name == "down->local"  # a pass that fell back makes facts only


def test_chain_primary_answers_and_all_down_raises():
    c = llm.Chain([llm.Fake(lambda p: "a", name="p"), llm.Fake(lambda p: "b", degraded=True)])
    assert c.complete("x") == "a" and not c.degraded
    with pytest.raises(llm.LLMError, match="all backends failed"):
        llm.Chain([Down(), Down()]).complete("x")


def test_openai_compatible_backend_sends_schema_and_key(monkeypatch):
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"], seen["auth"] = self.path, self.headers.get("Authorization")
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            out = json.dumps({"choices": [{"message": {"content": '{"notes": []}'}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    monkeypatch.setenv("TEST_KEY", "k123")
    b = llm.OpenAICompat("m", url=f"http://127.0.0.1:{srv.server_port}/v1", api_key_env="TEST_KEY", timeout=5)
    assert b.complete("hi", {"type": "object"}) == '{"notes": []}'
    assert seen["path"] == "/v1/chat/completions" and seen["auth"] == "Bearer k123"
    assert seen["body"]["response_format"]["type"] == "json_schema" and seen["body"]["temperature"] == 0


def test_openai_backend_failure_is_llm_error(monkeypatch):
    with pytest.raises(llm.LLMError):
        llm.OpenAICompat("m", url="http://127.0.0.1:9/v1", api_key_env=None, timeout=1).complete("x")
    monkeypatch.delenv("NO_SUCH_KEY", raising=False)
    with pytest.raises(llm.LLMError, match="NO_SUCH_KEY is not set"):
        llm.OpenAICompat("m", api_key_env="NO_SUCH_KEY").complete("x")
