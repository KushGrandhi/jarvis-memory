"""Pluggable model backends for the miner and the curator's judge (design §9 Q1).

A backend is anything with `name`, `degraded` and `complete(prompt, schema) -> str`.
The model is never trusted: callers parse and guard every answer in code.

`degraded` is set for a backend that fails the §5 gates (a local model today). The
curator then only adds facts: no merge, supersede, rule or promotion (design §4.6).

Config ($JARVIS_HOME/config.json, all optional). Changing model is a config change, nothing else:
  "llm": {"backend": "claude" | "ollama" | "openai", "model": "haiku", "timeout": 300,
          "degraded": false,
          "fallback": [{"backend": "ollama", "model": "qwen3:8b"}]}
  - "openai" is any OpenAI-compatible server (OpenAI, OpenRouter, Groq, vLLM, LM Studio,
    llama.cpp, Ollama's /v1): {"backend": "openai", "url": "https://openrouter.ai/api/v1",
    "model": "...", "api_key_env": "OPENROUTER_API_KEY"}. The key is read from that environment
    variable, never stored in config.
  - "fallback": backends tried in order when the one before fails, so memory keeps working
    without Claude. Once a pass falls back to a degraded backend, the pass stays degraded.
"""
import json
import os
import pwd
import shutil
import subprocess
import urllib.error
import urllib.request

from . import config

SYSTEM = "You are a precise information-extraction function. Output only JSON."
# a background job may have a thin PATH, so `claude` is also looked for in its usual homes
CLAUDE_PATHS = ("~/.local/bin/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude", "~/.claude/local/claude")


class LLMError(RuntimeError):
    """The model call failed or timed out; the caller retries on a later pass."""


def _claude_bin():
    found = shutil.which("claude")
    if found:
        return found
    for p in map(os.path.expanduser, CLAUDE_PATHS):
        if os.access(p, os.X_OK):
            return p
    raise LLMError("claude binary not found (PATH and %s)" % ", ".join(CLAUDE_PATHS))


class ClaudeCLI:
    """`claude -p` with no tools, no settings (so no Jarvis hooks fire inside it) and
    no session file (so its own run is never mined). Its cwd must already exist."""

    def __init__(self, model="haiku", timeout=300, degraded=False, cwd=None):
        self.model, self.timeout, self.degraded = model, timeout, degraded
        self.cwd = cwd or config.home()
        self.name = f"claude:{model}"

    def complete(self, prompt, schema=None):
        cmd = [_claude_bin(), "-p", "--model", self.model, "--no-session-persistence", "--tools", "",
               "--setting-sources", "", "--output-format", "json", "--system-prompt", SYSTEM]
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
        env.setdefault("HOME", os.path.expanduser("~"))
        env.setdefault("USER", pwd.getpwuid(os.getuid()).pw_name)  # without it, claude can't find its login
        # explicit PATH: ~/.local/bin (where claude lives) first, then the caller's PATH
        dirs = [os.path.expanduser("~/.local/bin")] + env.get("PATH", "").split(os.pathsep) + ["/usr/bin", "/bin"]
        env["PATH"] = os.pathsep.join(dict.fromkeys(d for d in dirs if d))
        os.makedirs(self.cwd, exist_ok=True)
        try:
            r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=self.cwd,
                               timeout=self.timeout, env=env)
        except subprocess.TimeoutExpired:
            raise LLMError(f"{self.name} timed out after {self.timeout}s")
        try:
            out = json.loads(r.stdout)
        except ValueError:
            raise LLMError(f"{self.name} exit {r.returncode}: {(r.stderr or r.stdout).strip()[:300]}")
        if out.get("is_error"):
            raise LLMError(f"{self.name}: {str(out.get('result'))[:300]}")
        return out.get("result", "")


class Ollama:
    """Local model. qwen3:8b scored 43% precision, so it defaults to degraded mode."""

    def __init__(self, model="qwen3:8b", timeout=300, degraded=True, num_predict=2000,
                 url="http://localhost:11434"):
        self.model, self.timeout, self.degraded = model, timeout, degraded
        self.num_predict, self.url = num_predict, url
        self.name = f"ollama:{model}"

    def complete(self, prompt, schema=None):
        body = {"model": self.model, "messages": [{"role": "user", "content": prompt}], "stream": False,
                "format": schema or "json", "think": False, "keep_alive": "30s",
                "options": {"temperature": 0, "seed": 1, "num_ctx": 16384, "num_predict": self.num_predict}}
        req = urllib.request.Request(self.url + "/api/chat", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        try:
            return json.loads(urllib.request.urlopen(req, timeout=self.timeout).read())["message"]["content"]
        except Exception as e:  # noqa: BLE001 - any transport failure means "retry later"
            raise LLMError(f"{self.name}: {e}")


class OpenAICompat:
    """Any OpenAI-compatible chat-completions server. Degraded (facts only) by default: a model
    hasn't passed the gates until shown to, so trusting it is an explicit "degraded": false."""

    def __init__(self, model, url="https://api.openai.com/v1", api_key_env="OPENAI_API_KEY", timeout=300,
                 degraded=True, max_tokens=2000):
        self.model, self.url, self.api_key_env = model, url.rstrip("/"), api_key_env
        self.timeout, self.degraded, self.max_tokens = timeout, degraded, max_tokens
        self.name = f"openai:{model}"

    def complete(self, prompt, schema=None):
        fmt = ({"type": "json_schema", "json_schema": {"name": "out", "schema": schema}} if schema
               else {"type": "json_object"})
        body = {"model": self.model, "temperature": 0, "max_tokens": self.max_tokens, "response_format": fmt,
                "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]}
        headers = {"Content-Type": "application/json"}
        if self.api_key_env:
            key = os.environ.get(self.api_key_env)
            if not key:
                raise LLMError(f"{self.name}: environment variable {self.api_key_env} is not set")
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(self.url + "/chat/completions", json.dumps(body).encode(), headers)
        try:
            out = json.loads(urllib.request.urlopen(req, timeout=self.timeout).read())
            return out["choices"][0]["message"]["content"] or ""
        except urllib.error.HTTPError as e:  # e.g. a provider that rejects json_schema: say why
            raise LLMError(f"{self.name}: HTTP {e.code}: {e.read()[:200].decode('utf-8', 'replace')}")
        except Exception as e:  # noqa: BLE001 - any transport or shape failure means "retry later"
            raise LLMError(f"{self.name}: {type(e).__name__}: {str(e)[:200]}")


class Chain:
    """Try backends in order; the first answer wins. `degraded` and `name` describe what has
    answered so far: once a degraded backend answers, the chain stays degraded for its life
    (one drain pass), so a pass never mixes rule-making and facts-only decisions."""

    def __init__(self, backends):
        self.backends = list(backends)
        self._degraded = False
        self.name = self.backends[0].name

    @property
    def degraded(self):
        return self._degraded or self.backends[0].degraded

    def complete(self, prompt, schema=None):
        errors = []
        for b in self.backends:
            try:
                out = b.complete(prompt, schema)
            except LLMError as e:
                errors.append(str(e))
                continue
            if b.degraded:
                self._degraded = True
            if b is not self.backends[0]:
                self.name = f"{self.backends[0].name}->{b.name}"
            return out
        raise LLMError("all backends failed: " + " | ".join(errors))


class Fake:
    """Tests: `respond(prompt) -> str | dict`. Records every prompt it was given."""

    def __init__(self, respond, degraded=False, name="fake"):
        self.respond, self.degraded, self.name, self.calls = respond, degraded, name, []

    def complete(self, prompt, schema=None):
        self.calls.append(prompt)
        out = self.respond(prompt)
        return out if isinstance(out, str) else json.dumps(out)


def settings():
    """$JARVIS_HOME/config.json as a dict ({} if absent)."""
    p = os.path.join(config.home(), "config.json")
    return json.load(open(p)) if os.path.exists(p) else {}


BACKENDS = {"claude": lambda c: ClaudeCLI(**{"model": "haiku", **c}),
            "ollama": lambda c: Ollama(**c),
            "openai": lambda c: OpenAICompat(**c)}


def from_config(conf=None):
    """The configured backend: Haiku via `claude -p` by default, with optional fallbacks."""
    c = dict(settings().get("llm") or {}) if conf is None else dict(conf)
    fallback = c.pop("fallback", None) or []
    chain = [c] + (fallback if isinstance(fallback, list) else [fallback])
    built = []
    for i, conf_i in enumerate(chain):
        conf_i = dict(conf_i)
        if i and "fallback" in conf_i:
            raise ValueError("a fallback entry can't have its own fallback; list them in order instead")
        kind = conf_i.pop("backend", "claude")
        if kind not in BACKENDS:
            raise ValueError(f"unknown llm backend {kind!r}")
        built.append(BACKENDS[kind](conf_i))
    return built[0] if len(built) == 1 else Chain(built)


def parse_json(text):
    """The first JSON object in a model answer (models wrap JSON in prose or fences)."""
    start = text.find("{")
    while start != -1:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        start = text.find("{", start + 1)
    raise ValueError("no JSON object in model output")
