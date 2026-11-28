"""Ports: the swappable parts of Jarvis (hosted-design rev 3.1, migration step 2).

Services talk only to these interfaces. Each has a real adapter (in `jarvis/adapters/`,
wrapping today's code) and an in-memory one, and every adapter must pass the same port
test suite (tests/test_ports.py). Replacing a component = a new adapter + one config line:

  config.json "ports": {"index": {"adapter": "sqlite_vec"}, "blobs": {"adapter": "local_fs"}, ...}

`build(cfg)` assembles them. Nothing here imports an adapter at module load, so `core`
and `services` can import this file without pulling in any backend.
"""
import dataclasses
from typing import Iterable, Optional, Protocol, runtime_checkable


@runtime_checkable
class LLM(Protocol):
    name: str
    degraded: bool

    def complete(self, prompt: str, schema: Optional[dict] = None) -> str: ...


@runtime_checkable
class Embedder(Protocol):
    dim: int

    def embed(self, texts: list, timeout: float = 60, purpose: str = "document") -> list:
        """purpose: "query" for a search, "document" for stored text or text compared with it."""
        ...

    def model_id(self, timeout: float = 2) -> Optional[str]: ...


@runtime_checkable
class BlobStore(Protocol):
    """Content-addressed raw transcripts. Never edited; a digest always names the same bytes."""

    def put_bytes(self, data: bytes) -> str: ...

    def put_file(self, path: str) -> str: ...

    def get(self, digest: str) -> Optional[bytes]: ...

    def exists(self, digest: str) -> bool: ...

    def typed_index(self, digest: str) -> Optional[dict]:
        """entry_id -> (session, text) for every Kush-typed, non-pasted entry, or None."""
        ...


@runtime_checkable
class DerivedStore(Protocol):
    """Rebuildable files made from transcripts (raw exchanges). Outside the vault and git."""

    def write(self, rel: str, text: str) -> None: ...

    def read(self, rel: str) -> Optional[str]: ...

    def paths(self, prefix: str = "") -> list: ...

    def remove(self, rel: str) -> None: ...


@runtime_checkable
class Index(Protocol):
    """Search over the vault (+ derived files): chunks, keyword + vector, fused."""

    def update(self) -> dict:
        """Bring the index up to date with its sources. -> {"indexed": n, "removed": n}."""
        ...

    def rebuild(self) -> dict: ...

    def search(self, query: str, k: int = 5, scope: Optional[str] = None, exclude: Iterable = (),
               kinds: Optional[Iterable] = None) -> list:
        """-> [{"path", "name", "kind", "heading", "text", "score"}], one hit per note, best first.
        `exclude`: note names to leave out (already shown). A vector index may return weak
        matches; callers apply their own relevance bar."""
        ...

    def neighbours(self, text: str, k: int = 12, kinds: Iterable = ("note",)) -> list: ...

    def scope_for(self, cwd: str) -> Optional[str]: ...

    def projects(self) -> list:
        """[(scope name, [paths entries])] for every active project note (a note with `paths`)."""
        ...

    def flagged_notes(self, scope: Optional[str]) -> list:
        """Active core/rule notes, global plus `scope`: [{"path","name","description","rule","core","scope"}],
        core first, then this scope's, then by name."""
        ...

    def scope_notes(self, scope: str) -> list:
        """Active notes in `scope` (and the project note itself): [{"name","description"}] by name."""
        ...

    def candidates(self, query: str, k: int, timeout: float) -> list:
        """Vector candidates for a prompt, closest first: [{"path","name","scope","kind","distance"}]
        (cosine distance, 0 = same). Raises OSError when vectors are unavailable."""
        ...

    def keyword(self, query: str, k: int = 5, scope: Optional[str] = None, exclude: Iterable = (),
                kinds: Optional[Iterable] = None) -> list:
        """Keyword-only hits (no embedder): same shape as search()."""
        ...


@runtime_checkable
class StateStore(Protocol):
    """Small named JSON documents: ledgers, mined offsets, skip lists. Atomic per name."""

    def load(self, name: str, default): ...

    def save(self, name: str, obj) -> None: ...


@runtime_checkable
class Queue(Protocol):
    """Captured transcript segments waiting to be mined."""

    def pending(self) -> list: ...

    def put(self, entry: dict) -> None:
        """Add or replace the entry for entry["session"]."""
        ...

    def remove(self, session: str) -> None: ...


@runtime_checkable
class Lock(Protocol):
    """The single-writer guarantee. `hold(name)` is a context manager; one holder per name."""

    def hold(self, name: str): ...


@runtime_checkable
class TokenStore(Protocol):
    """Device tokens, stored hashed. A token is write authority for its device."""

    def add(self, device: str) -> str:
        """Issue a new token for `device` (replacing any old one) -> the token, shown once."""
        ...

    def device_for(self, token: str) -> Optional[str]:
        """The device a valid, unrevoked token belongs to, else None."""
        ...

    def revoke(self, device: str) -> bool: ...

    def devices(self) -> list:
        """[{"device", "created", "revoked"}]."""
        ...


@runtime_checkable
class VaultStore(Protocol):
    """The notes (the truth). Every change is a commit with a reason.
    The services check sources before writing a flagged note; the git_fs adapter runs the
    guard again at commit time (defence in depth), and the hub runs it on pushes (step 8)."""

    def read(self, rel: str) -> Optional[str]: ...

    def write(self, rel: str, text: str) -> None: ...

    def delete(self, rel: str) -> None: ...

    def paths(self, prefix: str = "") -> list: ...

    def commit(self, actor: str, reason: str, paths: Optional[list] = None, model: str = "n/a",
               session: Optional[str] = None, trailers: Iterable = ()) -> list:
        """Commit pending changes (all, or `paths`) -> new commit ids."""
        ...

    def committed_ids(self) -> set:
        """Content ids of every note as committed at HEAD (a note not in here isn't through the guard)."""
        ...

    def content_id(self, text: str) -> str: ...

    def note_time(self, rel: str) -> Optional[str]:
        """ISO time of the last commit that touched `rel`, or None."""
        ...

    def log(self, n: int = 20) -> list:
        """Newest first: [{"id", "time", "subject", "body"}]."""
        ...

    def revert(self, commit_id: str, actor: str = "unknown", reason: str = "undo") -> str: ...

    def transaction(self):
        """Context manager: hold the vault write lock across reads, writes and commit."""
        ...

    def flush(self) -> list:
        """Commit others' pending edits under their own actor (an editor, a shell) -> commit ids."""
        ...


@dataclasses.dataclass
class Ports:
    vault: VaultStore
    blobs: BlobStore
    derived: DerivedStore
    index: Index
    embedder: Embedder
    llm: LLM
    state: StateStore
    queue: Queue
    lock: Lock
    tokens: TokenStore


DEFAULTS = {"vault": "git_fs", "blobs": "local_fs", "derived": "local_fs", "index": "sqlite_vec",
            "embedder": "ollama", "llm": "config", "state": "json_files", "queue": "state", "lock": "flock",
            "tokens": "hashed_file"}


def build(cfg, conf=None, llm=None):
    """Assemble the configured adapters. `conf` overrides config.json "ports"."""
    from . import config
    from .adapters import ADAPTERS
    if conf is None:
        try:
            conf = config.raw().get("ports") or {}
        except Exception:  # noqa: BLE001 - no config file: defaults
            conf = {}
    made = {}

    def pick(port):
        c = dict(conf.get(port) or {})
        name = c.pop("adapter", DEFAULTS[port])
        try:
            factory = ADAPTERS[port][name]
        except KeyError:
            raise ValueError(f"unknown {port} adapter {name!r}; known: {sorted(ADAPTERS[port])}")
        return factory(cfg, made, **c)

    for port in ("lock", "state", "queue", "tokens", "blobs", "derived", "embedder", "vault", "index"):
        made[port] = pick(port)
    made["llm"] = llm if llm is not None else pick("llm")
    return Ports(**made)
