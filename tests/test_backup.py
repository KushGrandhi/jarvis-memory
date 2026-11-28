"""Backups restore whole (build step B2). Uses a throwaway Keychain item and repo."""
import os
import shutil
import subprocess

import pytest
from conftest import note, write

from jarvis import backup, blobs, committer

pytestmark = pytest.mark.skipif(not shutil.which("restic"), reason="restic not installed")


@pytest.fixture
def keychain(monkeypatch):
    monkeypatch.setattr(backup, "KEYCHAIN_ITEM", "jarvis-backup-test")
    yield
    subprocess.run(["security", "delete-generic-password", "-s", "jarvis-backup-test"], capture_output=True)


def test_backup_and_restore(vault, keychain, tmp_path, monkeypatch):
    write(os.path.join(vault.vault, "n.md"), note("n", "remember me\n"))
    committer.commit(vault, actor="import")
    src = tmp_path / "t.jsonl"
    src.write_text("{}\n")
    blobs.put(vault.blobs, str(src))
    monkeypatch.setattr(backup, "repos", lambda d=None: [str(tmp_path / "repo")])
    assert backup.run(vault) == [str(tmp_path / "repo")]
    r = backup.restore_test(vault)
    assert r["head_matches"] and r["blobs_verified"] == 1
