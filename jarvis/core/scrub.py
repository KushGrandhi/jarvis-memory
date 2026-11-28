"""Secret scrubbing (design §4.5 step 3). Credentials are always scrubbed before a
transcript reaches any model, and anything that still looks like a secret in the
model's output drops the whole candidate: a leaked key in a git-versioned note
would need a history rewrite to purge.

Regexes plus an entropy check (stdlib only; gitleaks/detect-secrets aren't installed).
"""
import math
import re
from collections import Counter

PATTERNS = [
    ("aws_key", r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("github", r"\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}\b"),
    ("stripe", r"\b[rsp]k_(live|test)_[A-Za-z0-9]{8,}\b"),
    ("anthropic_openai", r"\bsk-(ant-)?[A-Za-z0-9_-]{20,}\b"),
    ("slack", r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
    ("google_api", r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ("private_key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("conn_string", r"\b[a-z][a-z0-9+]*://[^\s:/@]+:[^\s@/]{3,}@[^\s]+"),
    ("assignment", r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)\b"
                   r"\s*[:=]\s*['\"]?[^\s'\"]{6,}"),
    # prose, English or Hinglish: "password is X", "password hai X", "mera password X hai". The value
    # must hold a digit or symbol, so "password manager" or "token is expired" aren't secrets.
    ("stated", r"(?i)\b(password|passwd|pwd|secret|token|api[ _-]?key|access[ _-]?key)\s+"
               r"(?:(?:is|hai|tha|was|=|:)\s+)?['\"]?(?=[^\s'\"]*[0-9!@#$%^&*+])[^\s'\"]{6,}"),
    # 32+ hex is a key (Datadog etc.) unless it is a 40/64-char digest; uuids have dashes
    ("hex_key", r"\b(?![0-9a-fA-F]{64}\b)(?![0-9a-fA-F]{40}\b)[0-9a-fA-F]{32,}\b"),
]
RX = [(n, re.compile(p)) for n, p in PATTERNS]
LONG_WORD = re.compile(r"\b[A-Za-z0-9+/_-]{32,}\b")
HEX_ID = re.compile(r"[0-9a-fA-F-]{32,}")  # hex runs are judged by the hex_key rule above
REDACTED = "[REDACTED"


def _entropy(s):
    n = len(s)
    return -sum(v / n * math.log2(v / n) for v in Counter(s).values())


def _hits(text):
    out = [(n, m.span()) for n, rx in RX for m in rx.finditer(text)]
    for m in LONG_WORD.finditer(text):
        s = m.group(0)
        if (_entropy(s) > 4.3 and not HEX_ID.fullmatch(s)
                and any(c.isdigit() for c in s) and any(c.isalpha() for c in s)):
            out.append(("high_entropy", m.span()))
    return out


def scrub(text):
    """-> (text with secrets replaced by [REDACTED:kind], count)."""
    merged = []
    for n, (a, b) in sorted(_hits(text), key=lambda h: h[1][0]):
        if merged and a < merged[-1][2]:
            merged[-1][2] = max(merged[-1][2], b)
            continue
        merged.append([n, a, b])
    for n, a, b in reversed(merged):
        text = text[:a] + f"[REDACTED:{n}]" + text[b:]
    return text, len(merged)


def find_secrets(text):
    """Kinds of secret found. A redaction marker counts: output that echoes one was
    built around a secret and must not become a note."""
    kinds = [n for n, _ in _hits(text)]
    return kinds + (["redacted_marker"] if REDACTED in text else [])
