"""Content-addressed store for raw sources (transcripts). Stored once, never edited."""
import hashlib
import os
import tempfile


def put(blobs_dir, path):
    """Snapshot `path` (which may still be growing). The bytes that were hashed are
    the bytes written, through a unique temp file, so a concurrent append or a
    second writer can never leave a blob that doesn't match its name."""
    data = open(path, "rb").read()
    digest = hashlib.sha256(data).hexdigest()
    dest = os.path.join(blobs_dir, digest)
    if not os.path.exists(dest):
        os.makedirs(blobs_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=blobs_dir, prefix=".tmp-")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    return digest


def get(blobs_dir, digest):
    """Blob bytes, or None if missing or corrupted."""
    p = os.path.join(blobs_dir, digest)
    if not os.path.exists(p):
        return None
    data = open(p, "rb").read()
    return data if hashlib.sha256(data).hexdigest() == digest else None
