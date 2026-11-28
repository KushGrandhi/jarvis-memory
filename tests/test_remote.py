"""The vault's git remote: created on first push, idempotent, failures raise (D0 foundations)."""
import os

import pytest
from conftest import sh, write

from jarvis import committer, remote


def test_push_creates_the_local_remote_and_mirrors_head(vault, tmp_path):
    out = remote.push(vault)
    bare = os.path.join(os.environ["JARVIS_HOME"], "vault-remote.git")
    assert out == f"pushed main to {bare}"
    head = sh(vault.vault, "git", "rev-parse", "HEAD").strip()
    assert sh(bare, "git", "rev-parse", "main").strip() == head
    write(os.path.join(vault.vault, "n.md"), "x\n")
    committer.commit(vault, actor="import", reason="t")
    remote.push(vault)  # second push: same remote, no duplicate add
    assert sh(bare, "git", "rev-parse", "main").strip() == sh(vault.vault, "git", "rev-parse", "HEAD").strip()
    assert sh(vault.vault, "git", "remote").split() == ["jarvis"]


def test_push_failure_raises_so_jarvisd_warns(vault, tmp_path, monkeypatch):
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / "config.json").write_text('{"vault_remote": "%s"}' % (tmp_path / "missing" / "nope.git"))
    monkeypatch.setattr(remote, "ensure", lambda cfg: None)  # don't create it: simulate an unreachable remote
    sh(vault.vault, "git", "remote", "add", "jarvis", str(tmp_path / "missing" / "nope.git"))
    with pytest.raises(RuntimeError, match="vault push"):
        remote.push(vault)
