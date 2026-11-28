"""Undo without losing later edits (proof P1, design §4.1)."""
import os

from conftest import note, read, sh, write

from jarvis import committer

A = note("a", "Kush prefers tabs.\nKush uses vim.\n")
B = note("b", "Kush likes Python.\nKush writes tests.\n")


def setup_merge(cfg):
    pa, pb = os.path.join(cfg.vault, "a.md"), os.path.join(cfg.vault, "b.md")
    write(pa, A)
    write(pb, B)
    committer.commit(cfg, actor="import")
    # curator merges a into b
    write(pa, A.replace("description: a note\n", "description: a note\nsuperseded_by: b\n"))
    write(pb, B.replace("description: b note", "description: b note (merged a)") + "Kush prefers tabs.\nKush uses vim.\n")
    sha = committer.commit(cfg, actor="curator", reason="merge a into b")[0]
    return pa, pb, sha


def no_markers(text):
    return "<<<<<<<" not in text and ">>>>>>>" not in text


def test_plain_revert_restores_exactly(vault):
    pa, pb, sha = setup_merge(vault)
    committer.revert(vault, sha)
    assert read(pa) == A and read(pb) == B


def test_revert_keeps_later_edit_next_to_merged_lines(vault):
    pa, pb, sha = setup_merge(vault)
    write(pb, read(pb).replace("Kush writes tests.\n", "Kush writes tests first.\n"))
    committer.commit(vault)
    _, conflicted = committer.revert(vault, sha)
    b = read(pb)
    assert "Kush writes tests first." in b and no_markers(b)
    assert "description: b note\n" in b  # curator's frontmatter change undone, key by key
    assert "superseded_by" not in read(pa)
    assert sh(vault.vault, "git", "status", "--porcelain") == ""


def test_revert_keeps_edit_inside_merged_content(vault):
    pa, pb, sha = setup_merge(vault)
    write(pb, read(pb).replace("Kush uses vim.\n", "Kush uses neovim.\n"))
    committer.commit(vault)
    _, conflicted = committer.revert(vault, sha)
    b = read(pb)
    assert "neovim" in b and no_markers(b)
    assert read(pa) == A  # the original note is fully back


def test_revert_both_changed_description_keeps_both(vault):
    pa, pb, sha = setup_merge(vault)
    # curator had changed b's description; Kush edits it too -> both kept, visibly
    write(pb, read(pb).replace("description: b note (merged a)", "description: b note by kush"))
    committer.commit(vault)
    _, conflicted = committer.revert(vault, sha)
    b = read(pb)
    assert "b note by kush" in b and no_markers(b)
    assert conflicted == ["b.md"] and "[!jarvis-conflict]" in b


def test_range_revert_by_actor(vault):
    pa, pb, _ = setup_merge(vault)
    write(pa, read(pa) + "More by curator.\n")
    committer.commit(vault, actor="curator", reason="second pass")
    committer.revert_range(vault, by_actor="curator")
    assert read(pa) == A and read(pb) == B


def test_revert_of_a_commit_that_added_a_note(vault):
    path = os.path.join(vault.vault, "new.md")
    write(path, note("new", "added by curator\n"))
    sha = committer.commit(vault, actor="curator")[0]
    committer.revert(vault, sha)
    assert not os.path.exists(path)
    assert sh(vault.vault, "git", "status", "--porcelain") == ""


def test_background_status_never_breaks_a_commit(vault):
    """A watcher's `git status` used to grab index.lock and fail concurrent commits."""
    import threading
    stop = threading.Event()

    def spam():
        while not stop.is_set():
            committer._changed(vault.vault)
    t = threading.Thread(target=spam)
    t.start()
    try:
        for i in range(30):
            write(os.path.join(vault.vault, f"n{i}.md"), note(f"n{i}", "x\n"))
            assert committer.commit(vault, actor="curator", reason="race")
    finally:
        stop.set()
        t.join()
