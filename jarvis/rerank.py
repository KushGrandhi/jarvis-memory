"""LLM reranking of explicit searches (the model's search_memory, /v1/search, `jarvis search`).

Search returns its top `top_n` hits; one call to an OpenAI-compatible chat model reorders them,
and the top k are kept. Measured in jarvis-bench (docs/RERANK_PROTO.md): LoCoMo recall@5
0.627 -> 0.779, LongMemEval 0.966 -> 0.979. The main failure it fixes is a turn that repeats the
question's words outranking the turn that answers it.

Not used for per-prompt context: a call takes seconds, too slow for every message.

Off unless config.json has a "rerank" section:
  "rerank": {"url": "https://llm.kgai.pro/v1", "model": "gemini-4-hydrogen",
             "api_key_file": "~/.jarvis/rerank-key",   (or "api_key_env": "JARVIS_RERANK_KEY")
             "top_n": 20, "timeout": 20, "enabled": true}
`timeout` is a hard cap on the whole call. Any failure (timeout, HTTP error, unparsable answer,
bad config) keeps search's own order.

Privacy: the first 600 characters of up to `top_n` hits go to `url`; point it at a gateway you run.
"""
import json
import os
import re
import sys
import threading
import urllib.request

from . import config

PROMPT = """You rank passages from a person's memory for a search question.
Question: {q}

Passages:
{passages}

Rank the passages by how likely each one contains information needed to answer the question,
most likely first. A passage that only repeats the question's words without giving the answer ranks
below one that gives the answer. Reply with only a JSON list of all passage numbers, e.g. [3, 1, 2]."""
PASSAGE_CHARS = 600


def settings():
    try:
        c = config.raw().get("rerank")
    except Exception:  # noqa: BLE001 - a broken config must not break search
        return None
    if not isinstance(c, dict) or not c.get("model") or c.get("enabled") is False:
        return None
    return c


def pool_size(k, conf=None):
    """How many hits to fetch from search for a request of k (`conf`: settings(), read once)."""
    if not conf:
        return k
    try:
        return max(k, min(int(conf.get("top_n", 20)), 50))
    except (TypeError, ValueError):
        return k


def _timeout(c):
    try:
        return float(c.get("timeout", 20))
    except (TypeError, ValueError):
        return 20.0


def _key(c):
    if c.get("api_key_file"):
        return open(os.path.expanduser(c["api_key_file"])).read().strip()
    if c.get("api_key_env"):
        return os.environ.get(c["api_key_env"], "")
    return ""


def parse(answer, n):
    """'[3, 1, 2]' -> 1-based order over n passages; missing numbers keep their order at the end."""
    m = re.search(r"\[[\d,\s]*\]", answer or "")
    if not m:
        return None
    order = [i for i in json.loads(m.group(0)) if isinstance(i, int) and 1 <= i <= n]
    order = list(dict.fromkeys(order))
    return order + [i for i in range(1, n + 1) if i not in order]


def prompt_for(query, hits):
    lines = []
    for n, h in enumerate(hits, 1):
        text = str(h.get("text") or "").replace("\n", " ")[:PASSAGE_CHARS]
        lines.append(f"[{n}] ({h.get('path', '')}) {text}")
    return PROMPT.format(q=query, passages="\n".join(lines))


def chat(c, prompt):
    body = json.dumps({"model": c["model"], "temperature": 0,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    headers = {"Content-Type": "application/json"}
    key = _key(c)
    if key:
        headers["Authorization"] = "Bearer " + key
    url = c.get("url", "https://llm.kgai.pro/v1").rstrip("/") + "/chat/completions"
    with urllib.request.urlopen(urllib.request.Request(url, body, headers), timeout=_timeout(c)) as r:
        return json.load(r)["choices"][0]["message"]["content"]


def _with_deadline(fn, seconds):
    """fn() in a daemon thread; TimeoutError if it isn't done in `seconds` (urllib's own timeout
    is per socket operation, not for the whole call)."""
    box = {}

    def run():
        try:
            box["out"] = fn()
        except Exception as e:  # noqa: BLE001
            box["err"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        raise TimeoutError(f"no answer in {seconds:g}s")
    if "err" in box:
        raise box["err"]
    return box["out"]


def rerank(query, hits, k, complete=None, conf=None):
    """-> (top k hits, reranked: bool). `conf`: settings(), read once by the caller (read here if
    not given). `complete(prompt) -> str` replaces the HTTP call (tests)."""
    c = (conf if conf is not None else settings()) or {}
    if len(hits) < 2 or (complete is None and not c):
        return hits[:k], False
    prompt = prompt_for(query, hits)
    try:
        answer = _with_deadline(lambda: complete(prompt) if complete else chat(c, prompt), _timeout(c))
        order = parse(answer, len(hits))
    except Exception as e:  # noqa: BLE001 - any failure keeps search's own order
        print(f"jarvis rerank: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
        return hits[:k], False
    if order is None:
        print("jarvis rerank: unparsable answer, search order kept", file=sys.stderr)
        return hits[:k], False
    return [hits[i - 1] for i in order][:k], True
