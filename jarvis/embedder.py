"""Embedding providers behind one interface.

The index only knows `embed(texts, timeout) -> vectors` and `model_id()`. Ollama is the
first provider; another one is a class here plus a name in PROVIDERS, selected by
config.json `"embedder": {"provider": ..., "url": ..., "model": ..., "dim": ...}`.

Calls are batched, and a failed batch is retried with backoff while the caller's time
budget allows. Every failure surfaces as EmbedError, an OSError, which callers treat as
"vectors unavailable: use keyword search".
"""
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

QUERY_INSTRUCT = ("Instruct: Given a question or task, retrieve personal notes and memories "
                  "that are relevant to it\nQuery: ")


class EmbedError(OSError):
    pass


class OllamaEmbedder:
    def __init__(self, url="http://localhost:11434", model="qwen3-embedding:0.6b", dim=1024,
                 keep_alive="2h", batch=32, retries=2, query_prefix=QUERY_INSTRUCT):
        self.url, self.model, self.dim = url.rstrip("/"), model, int(dim)
        self.keep_alive, self.batch, self.retries = keep_alive, batch, retries
        self.query_prefix = query_prefix  # qwen3-embedding wants an instruction on queries only

    def embed(self, texts, timeout=60, purpose="document"):
        """-> one vector per text, in order. `timeout` is the budget for the whole call.
        purpose="query" puts the query instruction in front; documents are sent as they are."""
        if purpose == "query":
            texts = [self.query_prefix + t for t in texts]
        deadline = time.monotonic() + timeout
        out = []
        for i in range(0, len(texts), self.batch):
            out.extend(self._batch(texts[i:i + self.batch], deadline))
        return out

    def _batch(self, texts, deadline):
        body = json.dumps({"model": self.model, "input": texts, "keep_alive": self.keep_alive}).encode()
        err = "no time left"
        for attempt in range(self.retries + 1):
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:
                req = urllib.request.Request(f"{self.url}/api/embed", body, {"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=left) as resp:
                    vectors = json.load(resp)["embeddings"]
                if len(vectors) != len(texts) or any(len(v) != self.dim for v in vectors):
                    raise ValueError(f"expected {len(texts)} vectors of {self.dim} dims")
                return vectors
            except urllib.error.HTTPError as e:
                err = f"HTTP {e.code}"
                if e.code < 500:  # a bad request or a missing model will not get better
                    break
            except (OSError, ValueError, KeyError) as e:
                err = f"{type(e).__name__}: {e}"
                reason = getattr(e, "reason", e)
                if isinstance(reason, ConnectionRefusedError):
                    break  # nothing is listening: retrying only delays the keyword fallback
            pause = 0.5 * 2 ** attempt
            if attempt == self.retries or deadline - time.monotonic() <= pause:
                break
            time.sleep(pause)
        raise EmbedError(f"embedding failed ({self.model} at {self.url}): {err}")

    def model_id(self, timeout=2):
        """Model name plus its Ollama digest and dimension, so an `ollama pull` that changes
        the weights is noticed. None if Ollama is unreachable or the model is absent."""
        try:
            with urllib.request.urlopen(f"{self.url}/api/tags", timeout=timeout) as resp:
                for m in json.load(resp).get("models", []):
                    if self.model in (m.get("name"), m.get("model")):
                        return f"{self.model}@{m.get('digest', '?')[:12]}:{self.dim}"
        except (OSError, ValueError):
            return None
        return None


class GatewayEmbedder:
    """Any OpenAI-compatible POST /v1/embeddings server: the LLM gateway, or Ollama's /v1, vLLM,
    TEI. The model is only a name in config, so open-weight and hosted models use one route.
    The API key is read from the environment variable named in `api_key_env` at call time; it is
    never stored in config, index metadata, or an error message."""

    RETRY_CODES = (429, 500, 502, 503, 504)

    def __init__(self, url, model, dim, api_key_env=None, query_prefix="", query_options=None,
                 document_options=None, batch=32, retries=3):
        if not (url and model and dim):
            raise ValueError("needs url, model and dim")
        for name, opts in (("query_options", query_options), ("document_options", document_options)):
            if opts is not None and not isinstance(opts, dict):
                raise ValueError(f"{name} must be an object")
        self.url, self.model, self.dim = str(url).rstrip("/"), str(model), int(dim)
        self.api_key_env, self.query_prefix, self.batch = api_key_env, query_prefix or "", int(batch)
        # Extra request fields per purpose, e.g. {"task_type": "RETRIEVAL_QUERY"}; the server decides
        # which it accepts. Kept apart so documents and queries can be embedded asymmetrically.
        self.options = {"query": dict(query_options or {}), "document": dict(document_options or {})}
        self.retries = int(retries)
        self.host = urllib.parse.urlparse(self.url).netloc

    def embed(self, texts, timeout=60, purpose="document"):
        """-> one vector per text, in order. `timeout` is the budget for the whole call.
        purpose is "query" (a search) or "document" (anything stored, or compared with stored text)."""
        if purpose not in self.options:
            raise EmbedError(f"unknown embedding purpose {purpose!r}")
        if purpose == "query":
            texts = [self.query_prefix + t for t in texts]
        deadline = time.monotonic() + timeout
        out = []
        for i in range(0, len(texts), self.batch):
            out.extend(self._batch(texts[i:i + self.batch], deadline, purpose))
        return out

    def _batch(self, texts, deadline, purpose):
        headers = {"Content-Type": "application/json"}
        key = os.environ.get(self.api_key_env) if self.api_key_env else None
        if key:
            headers["Authorization"] = f"Bearer {key}"
        body = json.dumps({**self.options[purpose], "model": self.model, "input": texts,
                           "dimensions": self.dim}).encode()
        err = "no time left"
        for attempt in range(self.retries + 1):
            left = deadline - time.monotonic()
            if left <= 0:
                break
            req = urllib.request.Request(f"{self.url}/v1/embeddings", body, headers)
            try:
                with urllib.request.urlopen(req, timeout=left) as resp:
                    data = json.load(resp)["data"]
            except urllib.error.HTTPError as e:  # before OSError: HTTPError is a subclass of it
                err = f"HTTP {e.code}"
                if e.code not in self.RETRY_CODES:
                    break
            except (OSError, ValueError, KeyError, TypeError) as e:
                err = type(e).__name__
                if isinstance(getattr(e, "reason", e), ConnectionRefusedError):
                    break  # nothing listening: retrying only delays the keyword fallback
            else:
                ordered = sorted(data, key=lambda d: d.get("index", 0))
                vectors = [d.get("embedding") for d in ordered]
                if len(vectors) != len(texts) or any(not isinstance(v, list) or len(v) != self.dim for v in vectors):
                    raise EmbedError(f"embedding failed ({self.model} at {self.host}): unexpected vectors")
                return vectors
            pause = 0.5 * 2 ** attempt
            if attempt == self.retries or deadline - time.monotonic() <= pause:
                break
            time.sleep(pause)
        raise EmbedError(f"embedding failed ({self.model} at {self.host}): {err}")

    def model_id(self, timeout=2):
        """model@host:dim:<document options hash>, once one probe embedding comes back. Stored
        vectors depend on the model, the width and the document options, so a change to any of
        them rebuilds the index. None if the server is unreachable."""
        try:
            self.embed(["ping"], timeout=timeout)
        except OSError:
            return None
        opts = json.dumps(self.options["document"], sort_keys=True)
        return f"{self.model}@{self.host}:{self.dim}:{hashlib.sha256(opts.encode()).hexdigest()[:8]}"


PROVIDERS = {"ollama": OllamaEmbedder, "gateway": GatewayEmbedder}


def default():
    """The configured embedder. Environment variables win over config.json for the Ollama provider.
    A bad config raises EmbedError (an OSError), so search falls back to keywords instead of crashing."""
    from . import config
    try:
        conf = dict(config.raw().get("embedder") or {})
    except Exception:  # noqa: BLE001 - an unreadable config must not take search down
        conf = {}
    provider = conf.pop("provider", "ollama")
    if provider == "ollama":
        if os.environ.get("JARVIS_OLLAMA"):
            conf["url"] = os.environ["JARVIS_OLLAMA"]
        if os.environ.get("JARVIS_EMBED_MODEL"):
            conf["model"] = os.environ["JARVIS_EMBED_MODEL"]
    cls = PROVIDERS.get(provider)
    if cls is None:
        raise EmbedError(f"unknown embedder provider {provider!r}")
    try:
        return cls(**conf)
    except (TypeError, ValueError) as e:
        raise EmbedError(f"invalid embedder config for {provider}: {e}") from None
