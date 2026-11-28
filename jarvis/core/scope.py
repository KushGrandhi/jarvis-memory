"""Which project a session belongs to, from what the device reports (hosted-design change 4).

Pure: the server never runs git or resolves paths on its own disk for a device. The device
sends its cwd, git root and home folder (already resolved there); project notes list the
folders they cover in `paths`, either plain ("/Users/me/code/app", any device) or
device-qualified ("macbook:/Users/me/code/app", only that device).
"""
import os
import re


def slug(s, limit=60):
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", str(s).lower())).strip("-")[:limit].strip("-")


def _norm(p):
    return str(p).rstrip("/") or "/"


def path_for(entry, device):
    """A project note's paths entry -> the folder it means on `device`, or None."""
    entry = str(entry)
    m = re.match(r"^([A-Za-z0-9_.-]+):(/.*)$", entry)
    if m:
        return _norm(m.group(2)) if device and m.group(1) == device else None
    return _norm(os.path.expanduser(entry)) if entry.startswith("~") else _norm(entry)


def scope_of(cwd, git_root, home, projects, device=None):
    """-> (scope, fallback_root).

    `projects`: [(scope_name, [paths entries])] from the project notes. The longest project
    path containing cwd names the scope. Otherwise the git root's last two folders
    (~/…/Acme/core -> acme-core), with `fallback_root` set so the curator can create
    the project note. None: no project (no cwd, no repo, or the repo is the home folder)."""
    if not cwd:
        return None, None
    cwd = _norm(cwd)
    best = (0, None)
    for name, paths in projects:
        for entry in paths or []:
            p = path_for(entry, device)
            if p and (cwd == p or cwd.startswith(p + "/")) and len(p) > best[0]:
                best = (len(p), name)
    if best[1]:
        return best[1], None
    root = _norm(git_root) if git_root else None
    if root in (None, "/") or (home and root == _norm(home)):
        return None, None
    name = slug("-".join(root.split("/")[-2:]))
    return (name, root) if name else (None, None)
