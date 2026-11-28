"""Transcript uploads from devices: append-only, hash-chained, attributed (hosted-design step 5).

A device sends the bytes its transcript grew by, the offset they start at and the sha256 of
everything before them. The server appends only if that prefix is exactly what it holds, so
earlier bytes can never be rewritten. A mismatch (the harness rewrote or compacted the file)
starts a new chain for the session; the old chain's bytes stay as they were. Every blob is
recorded against the device that uploaded it, which is what `purge` uses.
"""
import hashlib
import time

UPLOADS = "uploads.json"            # "device/session" -> {"chain", "size", "sha256", "blob"}
BLOB_DEVICES = "blob_devices.json"  # digest -> device
MAX_APPEND = 32 * 1024 * 1024


class Conflict(Exception):
    """The device's prefix doesn't match what the server holds: start a new chain at offset 0."""

    def __init__(self, server_size):
        super().__init__(f"prefix mismatch; server holds {server_size} bytes")
        self.server_size = server_size


class Excluded(Exception):
    """The upload comes from an excluded folder: refused, nothing stored."""


def append(P, device, session, harness, offset, prefix_sha256, data, cwd=None, git_root=None, home=None,
           excluded=None):
    """-> {"next_offset", "chain", "queued"}. Raises Conflict or Excluded."""
    if not device or not session or "/" in session or len(data) > MAX_APPEND:
        raise ValueError("bad upload")
    if excluded and excluded(data, cwd):
        raise Excluded(cwd)
    key = f"{device}/{session}"
    with P.lock.hold("state"):
        uploads = P.state.load(UPLOADS, {})
        rec = uploads.get(key)
        current = (P.blobs.get(rec["blob"]) or b"") if rec else b""
        if offset != len(current) or prefix_sha256 != hashlib.sha256(current).hexdigest():
            if offset != 0 or prefix_sha256 != hashlib.sha256(b"").hexdigest():
                raise Conflict(len(current))
            # offset 0: the device restarted this session's upload (file rewritten): a new chain
            chain, old_blob, current = (rec["chain"] + 1 if rec else 0), None, b""
        else:
            chain, old_blob = (rec["chain"] if rec else 0), (rec["blob"] if rec else None)
        full = current + data
        digest = P.blobs.put_bytes(full)
        uploads[key] = {"chain": chain, "size": len(full), "sha256": hashlib.sha256(full).hexdigest(),
                        "blob": digest}
        P.state.save(UPLOADS, uploads)
        owners = P.state.load(BLOB_DEVICES, {})
        owners[digest] = device
        P.state.save(BLOB_DEVICES, owners)
        qsess = session if chain == 0 else f"{session}~{chain}"
        mined = (P.state.load("miner.json", {}).get(qsess) or {}).get("offset", 0)
        queued = False
        if len(full) > mined:
            q = P.state.load("queue.jsonl", [])
            old = next((e for e in q if e["session"] == qsess), None)
            e = {"state": "pending", "session": qsess, "harness": harness, "blob": digest, "size": len(full),
                 "offset": mined, "cwd": cwd, "git_root": git_root, "home": home, "device": device,
                 "ts": old["ts"] if old else time.time()}
            P.state.save("queue.jsonl", [x for x in q if x["session"] != qsess] + [e])
            queued = True
        if old_blob and old_blob != digest:  # the previous snapshot of this chain: a GC candidate
            gc = P.state.load("gc.json", [])
            if not any(g["blob"] == old_blob for g in gc):
                P.state.save("gc.json", gc + [{"blob": old_blob, "session": qsess}])
    return {"next_offset": len(full), "chain": chain, "queued": queued}


def device_of(P, digest):
    return P.state.load(BLOB_DEVICES, {}).get(digest)
