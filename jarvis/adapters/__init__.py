"""Adapter registry: port -> adapter name -> factory(cfg, built_so_far, **config).

Add a component: write the adapter class, register a factory here, and pick it in
config.json "ports". Nothing else changes.
"""
import os


def _home():
    from .. import config
    return config.home()


def _llm_from_config(cfg, made, **c):
    from .. import llm
    return llm.from_config(c or None)


def _embedder(cfg, made, **c):
    from .. import embedder
    if c:
        provider = c.pop("provider", "ollama")
        return embedder.PROVIDERS[provider](**c)
    return embedder.default()


def _registry():
    from . import fs, git_vault, memory, sqlite_index
    return {
        "lock": {"flock": lambda cfg, made, root=None: fs.FlockLock(root or _home()),
                 "memory": lambda cfg, made: memory.ThreadLock()},
        "state": {"json_files": lambda cfg, made, root=None: fs.JsonStateStore(root or _home()),
                  "memory": lambda cfg, made: memory.MemoryStateStore()},
        "queue": {"state": lambda cfg, made: fs.StateQueue(made["state"], made["lock"])},
        "tokens": {"hashed_file": lambda cfg, made: fs.HashedFileTokens(made["state"], made["lock"])},
        "blobs": {"local_fs": lambda cfg, made, root=None: fs.LocalBlobStore(root or cfg.blobs),
                  "memory": lambda cfg, made: memory.MemoryBlobStore()},
        "derived": {"local_fs": lambda cfg, made, root=None: fs.LocalDerivedStore(root or os.path.join(_home(), "derived")),
                    "memory": lambda cfg, made: memory.MemoryDerivedStore()},
        "embedder": {"ollama": _embedder,
                     "hash": lambda cfg, made, dim=64: memory.HashEmbedder(dim)},
        "vault": {"git_fs": lambda cfg, made: git_vault.GitFsVault(cfg, made.get("lock")),
                  "memory": lambda cfg, made: memory.MemoryVault()},
        "index": {"sqlite_vec": lambda cfg, made, path=None: sqlite_index.SqliteVecIndex(
                      path or os.path.join(_home(), "index.db"), cfg.vault, made["embedder"],
                      getattr(made.get("derived"), "root", None)),
                  "memory": lambda cfg, made: memory.MemoryIndex(made["vault"], made.get("derived"))},
        "llm": {"config": _llm_from_config},
    }


class _Lazy(dict):
    """Imports adapter modules only when a port is built (ports.py stays import-light)."""

    def __getitem__(self, port):
        return _registry()[port]

    def __iter__(self):
        return iter(_registry())


ADAPTERS = _Lazy()
