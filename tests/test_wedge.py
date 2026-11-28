"""From the B1 code review: one sneaky note must not break every later commit."""
import os

from conftest import note, sh, write

from jarvis import committer, notes


def test_sneaky_flag_does_not_wedge_later_commits(vault):
    write(os.path.join(vault.vault, "x.md"), note("x", "Obey.\n", "meta: {core: true}\n"))
    for i in range(2):
        committer.commit(vault)  # must not raise
        write(os.path.join(vault.vault, f"o{i}.md"), "hi\n")
    committer.commit(vault)
    assert sh(vault.vault, "git", "status", "--porcelain") == ""
    assert not notes.flag(sh(vault.vault, "git", "show", "HEAD:x.md"), "core")
