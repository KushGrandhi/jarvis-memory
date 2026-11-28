"""The vault hub (hosted-design step 8): the bare git repo every vault clone pushes to.

Its pre-receive hook refuses any push that adds or changes a core/rule note whose sources
don't verify. The hook is a separate git process: it never opens a blob itself, it asks the
running Jarvis server (`verify` over the unix socket), which checks through whatever BlobStore
is configured. Server down -> the push is refused and can be retried; never accepted unchecked.

  jarvis hub init [path]     create (or guard) the hub; default: config vault_remote
"""
import json
import os
import socket
import stat
import subprocess
import sys

ZERO = "0" * 40
HOOK = """#!/bin/sh
# Jarvis hub guard: every pushed core/rule note must cite sources the server can verify.
exec "{py}" "{me}" pre-receive "{sock}"
"""
POST = """#!/bin/sh
# Jarvis hub: tell the server a push arrived so its vault pulls it (best effort).
"{py}" "{me}" post-receive "{sock}" >/dev/null 2>&1 || true
"""


def init(path, sock):
    """Create the bare repo if needed and install the guard. -> path."""
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.exists(os.path.join(path, "HEAD")):
        os.makedirs(path, exist_ok=True)
        subprocess.run(["git", "init", "--bare", "--quiet", "-b", "main", path], check=True)
    for name, body in (("pre-receive", HOOK), ("post-receive", POST)):
        hook = os.path.join(path, "hooks", name)
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w") as f:
            f.write(body.format(py=sys.executable, me=os.path.abspath(__file__), sock=sock))
        os.chmod(hook, os.stat(hook).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return path


def notify(sock, timeout=5):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    try:
        s.connect(sock)
        s.sendall(json.dumps({"op": "hub_pushed"}).encode() + b"\n")
        s.recv(1024)
    finally:
        s.close()


def pull(cfg, remote_name="jarvis", branch="main"):
    """Bring the hub's new commits into the server's vault, under the vault lock.
    Fast-forward when possible; otherwise replay the server's unpushed commits on top
    (a conflict aborts and is reported, never auto-resolved). -> a short status."""
    from . import committer
    repo = cfg.vault
    with committer.lock(repo):
        committer.commit(cfg, locked=True)  # pending edits first, under their own actor
        if committer.git(repo, "fetch", "-q", remote_name, branch, check=False).returncode:
            return "fetch failed"
        ahead = committer.git(repo, "rev-list", "--count", f"{remote_name}/{branch}..HEAD", check=False).stdout.strip()
        if ahead in ("", "0"):
            r = committer.git(repo, "merge", "-q", "--ff-only", f"{remote_name}/{branch}", check=False)
            return "up to date" if r.returncode == 0 else f"ff failed: {r.stderr.strip()[:200]}"
        r = committer.git(repo, "rebase", "-q", f"{remote_name}/{branch}", check=False)
        if r.returncode:
            committer.git(repo, "rebase", "--abort", check=False)
            raise RuntimeError(f"hub pull: conflict replaying {ahead} local commit(s); resolve by hand")
        return f"rebased {ahead} local commit(s) onto the hub"


def _git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True)


def _changed_notes(old, new):
    """(commit, path, text) for every .md a pushed commit adds or modifies."""
    revs = _git("rev-list", new, "--not", "--all") if old == ZERO else _git("rev-list", f"{old}..{new}")
    for c in filter(None, revs.stdout.split()):
        out = _git("diff-tree", "--no-commit-id", "--root", "-r", "--diff-filter=AMR", "--name-only", "-z", c).stdout
        for p in filter(None, out.split("\0")):
            if p.endswith(".md"):
                yield c, p, _git("show", f"{c}:{p}").stdout


def verify_remote(sock, text, timeout=10):
    """Ask the server whether a note's flags are backed. -> (ok, reason)."""
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    try:
        s.connect(sock)
        s.sendall(json.dumps({"op": "verify", "text": text}).encode() + b"\n")
        buf = b""
        while chunk := s.recv(65536):
            buf += chunk
        out = json.loads(buf or b"{}")
        return bool(out.get("ok")), str(out.get("reason", ""))
    except (OSError, ValueError) as e:
        return False, f"server unreachable ({e}); push again once Jarvis is running"
    finally:
        s.close()


def pre_receive(sock, stdin=sys.stdin):
    """git pre-receive: exit status 1 refuses the whole push."""
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from jarvis.core import notes
    bad = []
    for line in stdin:
        old, new, ref = line.split()
        if new == ZERO:
            continue  # a branch deletion: nothing to verify
        for c, p, text in _changed_notes(old, new):
            if not any(notes.flag(text, k) for k in notes.FLAGS):
                continue  # plain notes need no evidence
            ok, why = verify_remote(sock, text)
            if not ok:
                bad.append(f"{c[:8]} {p}: {why}")
    if bad:
        print("Jarvis hub refused this push: core/rule notes need sources the server can verify.", file=sys.stderr)
        for b in bad:
            print("  " + b, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__" and len(sys.argv) >= 3 and sys.argv[1] == "pre-receive":
    sys.exit(pre_receive(sys.argv[2]))
if __name__ == "__main__" and len(sys.argv) >= 3 and sys.argv[1] == "post-receive":
    notify(sys.argv[2])
