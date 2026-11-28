import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from jarvis import blobs, committer  # noqa: E402
from jarvis.config import Config  # noqa: E402


def sh(cwd, *cmd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout


def read(p):
    return open(p, encoding="utf-8").read() if os.path.exists(p) else ""


def write(p, s):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(s)


def note(name, body, extra=""):
    return f"---\nname: {name}\ndescription: {name} note\n{extra}---\n\n{body}"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    repo = tmp_path / "vault"
    repo.mkdir()
    home = tmp_path / "home"
    monkeypatch.setenv("JARVIS_HOME", str(home))
    monkeypatch.setenv("JARVIS_VAULT", str(repo))
    sh(repo, "git", "init", "-q", "-b", "main")
    sh(repo, "git", "config", "user.name", "test")
    sh(repo, "git", "config", "user.email", "t@t")
    committer.init(str(repo))
    cfg = Config(vault=str(repo), blobs=str(home / "blobs" / "sha256"), ledger=str(home / "ledger.jsonl"))
    write(os.path.join(cfg.vault, "README.md"), "seed\n")
    committer.commit(cfg, actor="import", reason="seed")
    return cfg


def entry(uuid, text, session="s1", **kw):
    d = {"type": "user", "uuid": uuid, "sessionId": session, "entrypoint": "cli",
         "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}
    d.update(kw)
    return d


@pytest.fixture
def transcript(vault, tmp_path):
    """Store a synthetic transcript as a blob -> function(entries) -> digest."""
    def make(entries, name="t.jsonl"):
        p = tmp_path / name
        p.write_text("\n".join(json.dumps(e) for e in entries) + "\n")
        return blobs.put(vault.blobs, str(p))
    return make


def support_yes(prompt):
    """A support-check answer that agrees and names the first quote it was shown."""
    import ast
    import re
    m = re.search(r"^- ('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")", prompt, re.M)
    return {"supported": True, "quote": ast.literal_eval(m.group(1)) if m else "", "reason": "t"}
