"""Step 4: the server places a request from what the device reports, never from its own disk."""
import os

from conftest import note, write
from jarvis import daemon, index
from jarvis.core.scope import path_for, scope_of

PROJECTS = [("rea", ["laptop:/home/k/code/rea"]), ("app", ["/Users/k/app"]), ("app-api", ["/Users/k/app/api"])]


def test_device_qualified_paths_only_match_their_device():
    assert path_for("laptop:/home/k/code/rea", "laptop") == "/home/k/code/rea"
    assert path_for("laptop:/home/k/code/rea", "macbook") is None
    assert path_for("/Users/k/app/", "anything") == "/Users/k/app"
    assert scope_of("/home/k/code/rea/src", None, "/home/k", PROJECTS, "laptop") == ("rea", None)
    assert scope_of("/home/k/code/rea/src", None, "/home/k", PROJECTS, "macbook") == (None, None)


def test_longest_project_wins_then_repo_root_fallback():
    assert scope_of("/Users/k/app/api/x", "/Users/k/app", "/Users/k", PROJECTS, "m")[0] == "app-api"
    assert scope_of("/srv/w/core/lib", "/srv/w/core", "/home/k", PROJECTS, "m") == ("w-core", "/srv/w/core")
    assert scope_of("/home/k/notes", "/home/k", "/home/k", PROJECTS, "m") == (None, None)  # the home folder isn't a project
    assert scope_of("", None, None, PROJECTS) == (None, None)


def test_device_request_uses_device_paths_and_no_server_path(vault):
    write(os.path.join(vault.vault, "Claude", "projects", "rea.md"),
          note("rea", "Project rea.\n", "paths:\n  - laptop:/home/k/code/rea\n"))
    write(os.path.join(vault.vault, "Claude", "home", "rea-tests.md"),
          note("rea-tests", "In rea, run cargo nextest.\n", "scope: rea\n"))
    started = daemon.start(vault)
    state, stop, single = started
    try:
        with state.index_lock:  # the watcher thread indexes too: one writer at a time
            index.ensure_model(state.db)
            index.index(state.db, vault.vault, use_vectors=False)
        req = {"op": "session", "cwd": "/home/k/code/rea/src", "git_root": "/home/k/code/rea", "home": "/home/k",
               "device": "laptop", "search_cmd": "jarvis-edge search"}
        text = daemon.handle(state, req)
        assert 'project="rea"' in text and "rea-tests" in text  # the project's notes, found by device path
        assert vault.vault not in text and "jarvis-edge search" in text  # nothing points at the server's disk
        other = daemon.handle(state, dict(req, device="macbook"))
        assert 'project="rea"' not in other  # same path on another device is not that project
    finally:
        stop.set()
        single.close()
