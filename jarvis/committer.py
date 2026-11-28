"""The one serialised committer (design §4.1): every vault change becomes a commit
with trailers, after passing the trust guard. All writers share one lock."""
import contextlib
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import time

from . import guard, notes

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "jarvis")
GITIGNORE = ".obsidian/\n.trash/\n.DS_Store\nJarvis/\n"
CONFLICT_CODES = {"UD", "DU", "AU", "UA", "DD", "AA", "UU"}


def git(repo, *args, check=True, env=None):
    """Run git. Never takes optional locks (a background `git status` must not make
    a concurrent commit fail), and retries briefly if another writer holds index.lock."""
    for attempt in range(5):
        r = subprocess.run(["git", "--no-optional-locks", "-C", repo, *args], capture_output=True, text=True,
                           env=dict(os.environ, **(env or {})))
        if r.returncode == 0 or "index.lock" not in r.stderr:
            break
        time.sleep(0.2 * (attempt + 1))
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r


@contextlib.contextmanager
def lock(repo):
    """The vault-wide write lock. Hold it across write AND commit."""
    with open(os.path.join(repo, ".git", "jarvis.lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def init(repo):
    """Make `repo` a Jarvis vault: git repo, ignores, merge driver. Idempotent."""
    if not os.path.isdir(os.path.join(repo, ".git")):
        git(repo, "init", "-q", "-b", "main")
    gi = os.path.join(repo, ".gitignore")
    have = open(gi).read() if os.path.exists(gi) else ""
    missing = [l for l in GITIGNORE.splitlines() if l not in have.splitlines()]
    if missing:
        with open(gi, "a") as f:
            f.write(("" if not have or have.endswith("\n") else "\n") + "\n".join(missing) + "\n")
    ga = os.path.join(repo, ".gitattributes")
    if "merge=jarvis" not in (open(ga).read() if os.path.exists(ga) else ""):
        with open(ga, "a") as f:
            f.write("*.md merge=jarvis\n")
    # .git/config is not cloned: every clone must run init to get the driver
    git(repo, "config", "merge.jarvis.name", "Jarvis lossless markdown merge")
    git(repo, "config", "merge.jarvis.driver", f"{sys.executable} {BIN} merge-driver %O %A %B %P %X %Y")


def _sha256(path):
    try:
        return hashlib.sha256(open(path, "rb").read()).hexdigest()
    except FileNotFoundError:
        return None


def _ledger_hit(ledger, path, digest):
    """The Claude Code ledger entry that wrote exactly these bytes, if any."""
    if not ledger or digest is None or not os.path.exists(ledger):
        return None
    rp, hit = os.path.realpath(path), None
    for line in open(ledger):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("sha256") == digest and os.path.realpath(e.get("path", "")) == rp:
            hit = e
    return hit


def _changed(repo):
    st = git(repo, "status", "--porcelain", "-z", "--untracked-files=all").stdout.split("\0")
    out, skip = [], False
    for ent in st:
        if skip or not ent:
            skip = False
            continue
        if ent[0] in "RC":
            skip = True  # rename/copy: next field is the old path
        out.append(ent[3:])
    return out


def _read(path):
    # surrogateescape: a non-UTF-8 file round-trips byte for byte instead of crashing
    return open(path, encoding="utf-8", errors="surrogateescape").read()


def _write(path, text):
    with open(path, "w", encoding="utf-8", errors="surrogateescape") as f:
        f.write(text)


def _blob_id(text):
    data = text.encode("utf-8", "surrogateescape")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _head_blobs(repo):
    """git blob ids of every file in HEAD (to recognise unchanged or renamed notes)."""
    out = git(repo, "ls-tree", "-r", "HEAD", check=False).stdout
    return {line.split()[2] for line in out.splitlines()}


def _guard_files(cfg, repo, paths, actor):
    """Run the guard over `paths` in the working tree, rewriting files it refuses."""
    head, trailer = _head_blobs(repo), []
    for p in paths:
        full = os.path.join(repo, p)
        if not p.endswith(".md") or not os.path.exists(full):
            continue
        new = _read(full)
        text, gnotes = guard.check(new, actor, cfg.blobs, unchanged=_blob_id(new) in head)
        if text != new:
            _write(full, text)
        trailer += [f"{n} on {p}" for n in gnotes]
    return trailer


def commit(cfg, actor=None, paths=None, reason="file change detected", model="n/a", session=None,
           trailers=(), locked=False):
    """Commit pending vault changes -> list of new commit SHAs.

    actor=None: attribute per file from the Claude Code ledger, else 'unknown'.
    Pipeline callers (curator, migrate) pass their actor and must hold the lock
    across their write and this commit (locked=True)."""
    repo = cfg.vault
    with contextlib.nullcontext() if locked else lock(repo):
        tracked = set(git(repo, "ls-files").stdout.splitlines())
        groups = {}
        for p in _changed(repo):
            full = os.path.join(repo, p)
            if (paths and p not in paths) or not (os.path.exists(full) or p in tracked):
                continue  # vanished before we got to it
            who, sess = actor, session
            if who is None:
                hit = _ledger_hit(cfg.ledger, full, _sha256(full))
                who, sess = ("claude-code", hit.get("session_id")) if hit else ("unknown", None)
            groups.setdefault((who, sess), []).append(p)

        made = []
        for (who, sess), ps in groups.items():
            guard_notes = _guard_files(cfg, repo, ps, who)
            git(repo, "add", "-A", "--", *ps)
            lines = [f"Actor: {who}", f"Session: {sess or 'n/a'}", f"Model: {model}", f"Reason: {reason}",
                     *trailers, *guard_notes]
            subject = f"{who}: {', '.join(ps) if len(ps) <= 3 else f'{len(ps)} files'}"
            if git(repo, "diff", "--cached", "--quiet", "--", *ps, check=False).returncode == 0:
                continue  # nothing left to commit for these paths
            # --only: commit exactly these guarded paths, never whatever else was staged
            git(repo, "commit", "-q", "--only", "-m", subject + "\n\n" + "\n".join(lines) + "\n", "--", *ps)
            made.append(git(repo, "rev-parse", "HEAD").stdout.strip())
        return made + audit(cfg, locked=True)


def audit(cfg, locked=False):
    """Tree-wide invariant: every committed note with `core`/`rule` has verified
    sources. Catches what got past the per-commit guard (e.g. a raw `git commit`).
    Notes with pending edits are left alone; their next commit is guarded anyway."""
    repo, bad = cfg.vault, []
    with contextlib.nullcontext() if locked else lock(repo):
        dirty = set(_changed(repo))
        for p in git(repo, "ls-files", "*.md").stdout.splitlines():
            full = os.path.join(repo, p)
            if p in dirty or not os.path.exists(full):
                continue
            text = _read(full)
            if any(notes.flag(text, k) for k in notes.FLAGS) and not guard.verify_sources(text, cfg.blobs)[0]:
                _write(full, notes.strip_flags(text))
                bad.append(p)
        if not bad:
            return []
        msg = (f"guard: strip unverified flags in {len(bad)} note(s)\n\nActor: guard\n"
               f"Reason: core/rule present without Kush-typed sources\nNotes: {', '.join(bad)}\n")
        git(repo, "commit", "-q", "--only", "-m", msg, "--", *bad)
        return [git(repo, "rev-parse", "HEAD").stdout.strip()]


def _settle_structural(repo):
    """After a revert/merge, keep whichever side still has the file."""
    for line in git(repo, "status", "--porcelain").stdout.splitlines():
        code, p = line[:2], line[3:]
        if code in CONFLICT_CODES:
            if os.path.exists(os.path.join(repo, p)):
                git(repo, "add", "--", p)
            else:
                git(repo, "rm", "-q", "--", p)
    if git(repo, "diff", "--name-only", "--diff-filter=U").stdout.strip():
        raise RuntimeError("unresolved paths after merge")


def revert(cfg, sha, actor="unknown", reason="undo"):
    """Undo one commit without losing later edits (design §4.1). -> (sha, conflicted)."""
    repo = cfg.vault
    with lock(repo):
        commit(cfg, locked=True)  # flush pending edits first so they are attributed, not lost
        r = git(repo, "revert", "--no-commit", sha, check=False,
                env={"JARVIS_MERGE_WHY": f"revert of {sha[:8]} vs later edit"})
        try:
            _settle_structural(repo)
        except RuntimeError:
            git(repo, "revert", "--abort", check=False)
            raise RuntimeError(f"revert of {sha[:8]} failed: {r.stderr.strip()}")
        staged = git(repo, "diff", "--cached", "--name-only", "-z").stdout.split("\0")
        staged = [p for p in staged if p]
        # a revert must not bring back a flag the guard (or a demotion) removed
        guard_notes = _guard_files(cfg, repo, staged, actor)
        present = [p for p in staged if os.path.exists(os.path.join(repo, p))]  # deletions are already staged
        if present:
            git(repo, "add", "-A", "--", *present)
        conflicted = [p for p in staged if p.endswith(".md") and os.path.exists(os.path.join(repo, p))
                      and "[!jarvis-conflict]" in open(os.path.join(repo, p)).read()
                      and "[!jarvis-conflict]" not in git(repo, "show", f"HEAD:{p}", check=False).stdout]
        subject = git(repo, "log", "-1", "--format=%s", sha).stdout.strip()
        msg = (f'Revert "{subject}"\n\nReverts: {sha}\nActor: {actor}\nReason: {reason}\n'
               f"Conflicts-Kept-Both: {', '.join(conflicted) or 'none'}\n" + "".join(n + "\n" for n in guard_notes))
        git(repo, "commit", "-q", "--allow-empty", "-m", msg)
        audit(cfg, locked=True)
        return git(repo, "rev-parse", "HEAD").stdout.strip(), conflicted


def revert_range(cfg, by_actor, since=None, actor="unknown", reason="undo range"):
    """Undo every commit by `by_actor` (optionally only since a date), newest first.
    For a bad pass noticed late. Emergency-only: an exception to 'no manual commands'."""
    if by_actor == "guard":
        raise ValueError("guard commits can't be range-reverted")
    args = ["log", "--format=%H", "--no-merges", f"--grep=^Actor: {by_actor}$"]
    if since:
        args.append(f"--since={since}")
    shas = git(cfg.vault, *args).stdout.split()
    return [revert(cfg, s, actor=actor, reason=f"{reason} ({by_actor} since {since or 'start'})") for s in shas]
