"""Replica mode (hosted-design step 8): a read-only follower of the server, for offline use
on the Mac. It never syncs with an edge, only with the cloud:

- the vault: cloned from the hub, then fetched and reset to the hub's main (it never writes);
- a derived snapshot from the server: raw exchanges (derived/transcripts) plus the typed-entry
  index of every blob a note cites, so "Kush said" quotes and transcript hits work offline;
- its own index over both, served read-only on localhost by `jarvis serve-http --mode replica`.

It refuses to serve when the server's format_version is newer than its own code.
config.json "replica": {"hub": "<git url>", "server": "<url>", "token_file": "<machine token file>"}
"""
import io
import json
import os
import subprocess
import tarfile
import time
import urllib.request

from . import config

TYPED = "typed_index.json"


class SnapshotBlobs:
    """A read-only BlobStore that knows only typed entries (from the snapshot), never bytes."""

    def __init__(self, path):
        self.path, self._idx, self._mtime = path, {}, None

    def _load(self):
        try:
            m = os.path.getmtime(self.path)
        except OSError:
            return {}
        if m != self._mtime:
            with open(self.path) as f:
                self._idx = json.load(f)
            self._mtime = m
        return self._idx

    def typed_index(self, digest):
        hit = self._load().get(digest)
        return None if hit is None else {k: tuple(v) for k, v in hit.items()}

    def get(self, digest):
        return None

    def exists(self, digest):
        return digest in self._load()

    def put_bytes(self, data):
        raise PermissionError("a replica is read-only")

    put_file = put_bytes


def snapshot(cfg, blobs_store, derived_root, format_version):
    """Server side: tar.gz of derived/transcripts + the typed index of every cited blob."""
    from .core import notes, sources
    from .adapters.git_vault import GitFsVault
    v = GitFsVault(cfg)
    typed = {}
    for rel in v.paths():
        for ref in (notes.meta(v.read(rel) or "") or {}).get("sources") or []:
            m = sources.SOURCE_REF.match(str(ref))
            if m and m.group(1) not in typed:
                idx = blobs_store.typed_index(m.group(1))
                if idx is not None:
                    typed[m.group(1)] = {k: list(val) for k, val in idx.items()}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        meta = json.dumps({"format_version": format_version, "at": time.time()}).encode()
        for name, data in (("snapshot.json", meta), (TYPED, json.dumps(typed).encode())):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tar.addfile(ti, io.BytesIO(data))
        tdir = os.path.join(derived_root, "transcripts")
        if os.path.isdir(tdir):
            tar.add(tdir, arcname="derived/transcripts")
    return buf.getvalue()


class TooNew(RuntimeError):
    pass


def apply_snapshot(home, data, my_format):
    """Replica side: unpack a snapshot into `home` (derived/ + typed index). Refuses a newer format."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        meta = json.load(tar.extractfile("snapshot.json"))
        if int(meta.get("format_version", 0)) > my_format:
            raise TooNew(f"server data format {meta['format_version']} is newer than this replica's code "
                         f"({my_format}): update jarvis on this machine")
        staging = os.path.join(home, ".snapshot-new")
        subprocess.run(["rm", "-rf", staging], check=False)
        os.makedirs(staging)
        for m in tar.getmembers():  # only regular files under the expected names, no path tricks
            if not (m.isfile() or m.isdir()) or m.name.startswith("/") or ".." in m.name.split("/"):
                continue
            if m.name in (TYPED, "snapshot.json") or m.name.startswith("derived/transcripts"):
                try:
                    tar.extract(m, staging, filter="data")
                except TypeError:  # Python without extraction filters: names were checked above
                    tar.extract(m, staging)
    subprocess.run(["rm", "-rf", os.path.join(home, "derived")], check=False)
    if os.path.isdir(os.path.join(staging, "derived")):
        os.replace(os.path.join(staging, "derived"), os.path.join(home, "derived"))
    os.replace(os.path.join(staging, TYPED), os.path.join(home, TYPED))
    os.replace(os.path.join(staging, "snapshot.json"), os.path.join(home, "snapshot.json"))
    subprocess.run(["rm", "-rf", staging], check=False)
    return meta


def pull_vault(hub, vault):
    """Clone, or fetch + hard reset to the hub's main: the replica's vault is never edited."""
    if not os.path.isdir(os.path.join(vault, ".git")):
        subprocess.run(["git", "clone", "-q", hub, vault], check=True)
        return "cloned"
    subprocess.run(["git", "-C", vault, "fetch", "-q", "origin", "main"], check=True)
    subprocess.run(["git", "-C", vault, "reset", "-q", "--hard", "origin/main"], check=True)
    return "updated"


def sync(cfg, my_format, fetch=None):
    """One replica sync: vault from the hub, snapshot from the server. -> status dict."""
    conf = config.raw().get("replica") or {}
    out = {"vault": pull_vault(conf["hub"], cfg.vault)}
    if fetch is None:
        tok = open(os.path.expanduser(conf["token_file"])).read().strip()

        def fetch():
            req = urllib.request.Request(conf["server"].rstrip("/") + "/v1/admin/snapshot",
                                         headers={"Authorization": f"Bearer {tok}"})
            return urllib.request.urlopen(req, timeout=120).read()
    out["snapshot"] = apply_snapshot(config.home(), fetch(), my_format)
    return out
