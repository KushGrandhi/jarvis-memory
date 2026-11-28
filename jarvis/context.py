"""What the model sees (design §3, §4.3): a session block and per-prompt hits.

Shim (hosted-design step 3): the logic lives in jarvis/services/context.py, over ports.
These entry points keep their old signatures (an open index db, the vault path, the blob
dir) and wrap them in adapters. Tunables set on this module are passed through.

Session start: core notes and rules, global plus the current project's scope, the
project's newest episode titles, then one instruction to search/read the vault. Per prompt
(off unless config prompt_hints is on): at most a few memories that pass a relevance bar,
a one-line pointer when only another project's session is close, otherwise nothing.
Both are hard capped so they fit Codex's ~2.5k-token hook limit and small local models.
"""
import os

import re

from . import index, notes, version
from .core.text import (FILLER, SYSTEM_PREFIXES, _date_of, _project_of, _safe, _session_key,  # noqa: F401
                        _title, _words5, content_words, is_system_text)
from .services import context as _svc

SESSION_MAX_CHARS = 8000   # ~2k tokens
PROMPT_MAX_CHARS = 10000   # ~2.5k tokens of per-prompt memory
HIT_TEXT_CHARS = 800
TOP_K = 4
# Per-prompt bar (D3 retrieval bar, 2026-11-07). On 154 real prompts the old rule (best <= 0.65,
# fill to 10k chars) fired on 122 at ~9.6k chars with precision 0.11. Raw exchanges from other
# projects matched by tone ("lets commit it"), not topic. Tuned on that set and the dev questions:
NEAR = 0.42                # notes, and this project's episodes/exchanges, at or under this
FAR = 0.40                 # another project's episodes/exchanges: this close ...
FAR_SHARED_WORDS = 3       # ... and sharing this many distinctive (5+ letter) words with the prompt
K_CANDIDATES = 400         # vector candidates per prompt (all chunk kinds)
MAX_UNITS = 3              # memories per prompt; stop when the bar stops, never fill a budget
EPISODE_CHARS = 2000
EXCHANGE_CHARS = 1500
N_RECENT_EPISODES = 3      # session start: the newest episode titles for this project
SEARCH_CMD = os.path.join(version.ROOT, "bin", "jarvis") + " search"  # `jarvis` is not on PATH


TUNABLES = ("SESSION_MAX_CHARS", "PROMPT_MAX_CHARS", "HIT_TEXT_CHARS", "TOP_K", "NEAR", "FAR", "FAR_SHARED_WORDS",
            "K_CANDIDATES", "MAX_UNITS", "EPISODE_CHARS", "EXCHANGE_CHARS", "N_RECENT_EPISODES")


class _ModuleEmbedder:
    """index.embed, looked up at call time (so tests and config changes apply)."""

    @property
    def dim(self):
        return index._configured_dim()

    def embed(self, texts, timeout=60, purpose="document"):
        return index.embed_with(index.embed, texts, timeout, purpose)  # index.embed may be a 2-arg stand-in

    def model_id(self, timeout=2):
        return index.model_id(timeout)


class _Local:
    """The ports a legacy call needs, built from (db, vault, blobs_dir)."""

    def __init__(self, db, vault, blobs_dir):
        from types import SimpleNamespace
        from .adapters.fs import LocalBlobStore, LocalDerivedStore
        from .adapters.sqlite_index import SqliteVecIndex
        from .adapters.git_vault import GitFsVault
        cfg = SimpleNamespace(vault=vault, blobs=blobs_dir or "", ledger="")
        self.vault = GitFsVault(cfg)
        self.blobs = LocalBlobStore(blobs_dir) if blobs_dir else _NoBlobs()
        self.derived = LocalDerivedStore(index.derived_root())
        self.index = SqliteVecIndex.from_db(db, vault, _ModuleEmbedder(), self.derived.root)


class _NoBlobs:
    def typed_index(self, digest):
        return None


def _sync():
    for name in TUNABLES:
        setattr(_svc, name, globals()[name])


def session_block(db, vault, cwd, health=(), blobs_dir=None):
    """Core notes and rules for this session's scope -> (text, names_injected)."""
    _sync()
    return _svc.session(_Local(db, vault, blobs_dir), cwd, health, label=vault, search_cmd=SEARCH_CMD)


def recent_episodes(vault, cwd, scope, n=N_RECENT_EPISODES):
    return _svc.recent_episodes(_VaultOnly(vault), cwd and __import__("os").path.realpath(cwd), scope, n)


class _VaultOnly:
    def __init__(self, vault):
        from types import SimpleNamespace
        from .adapters.git_vault import GitFsVault
        self.vault = GitFsVault(SimpleNamespace(vault=vault, blobs="", ledger=""))


def _in_project(folder, cwd):
    import os as _os
    return _svc.in_project(folder, cwd and _os.path.realpath(cwd), _os.path.realpath(_os.path.expanduser("~")))


def prompt_block(db, vault, prompt, cwd, embed_timeout=0.3, exclude=(), full_text=False):
    """The per-prompt bar -> (text, names shown, used_vectors)."""
    _sync()
    return _svc.prompt(_Local(db, vault, None), prompt, cwd and __import__("os").path.realpath(cwd),
                       embed_timeout=embed_timeout, exclude=exclude, full_text=full_text, label=vault,
                       search_cmd=SEARCH_CMD)
