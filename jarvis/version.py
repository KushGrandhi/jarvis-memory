"""Fingerprint of the code jarvisd runs. Stdlib only.

jarvisd is long-lived and nothing reloads it, so a running daemon can serve older code than
the repo holds. The daemon reports the hash it started with (`status`); the gate compares it
with the repo's current hash before any V/J run and refuses on a mismatch."""
import hashlib
import os

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def code_hash(root=ROOT):
    h = hashlib.sha256()
    files = [os.path.join("jarvis", n) for n in os.listdir(os.path.join(root, "jarvis")) if n.endswith(".py")]
    files += [os.path.join("bin", n) for n in os.listdir(os.path.join(root, "bin"))]
    for rel in sorted(files):
        h.update(rel.encode() + b"\0" + open(os.path.join(root, rel), "rb").read() + b"\0")
    return h.hexdigest()[:16]
