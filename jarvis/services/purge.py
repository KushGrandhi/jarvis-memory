"""Undo everything a device contributed (hosted-design AC3): `jarvis token revoke <d> --purge`.

Notes keep only the sources that didn't come from the device's uploads; a note left with no
sources came only from that device and is removed. Queued and staged work from it is dropped.
One commit, actor "purge", so the whole purge can itself be reverted.
"""
from ..core import notes, sources as source_rules
from . import ingest


def purge(P, device):
    owners = P.state.load(ingest.BLOB_DEVICES, {})
    bad = {d for d, dev in owners.items() if dev == device}

    def from_device(ref):
        m = source_rules.SOURCE_REF.match(str(ref))
        return bool(m) and m.group(1) in bad

    removed, edited, touched = [], [], []
    with P.vault.transaction():
        P.vault.flush()
        for rel in P.vault.paths():
            text = P.vault.read(rel) or ""
            m = notes.meta(text) or {}
            refs = m.get("sources") or []
            keep = [r for r in refs if not from_device(r)]
            if len(keep) == len(refs):
                continue
            if keep:
                P.vault.write(rel, _with_sources(text, keep))
                edited.append(rel)
            else:
                P.vault.delete(rel)
                removed.append(rel)
            touched.append(rel)
        commit = None
        if touched:
            made = P.vault.commit("purge", f"purge device {device}: {len(removed)} removed, {len(edited)} edited",
                                  paths=touched, trailers=[f"Device: {device}"])
            commit = made[0] if made else None
    with P.lock.hold("state"):
        P.state.save("queue.jsonl", [e for e in P.state.load("queue.jsonl", []) if e.get("device") != device])
        P.state.save("staged.jsonl", [c for c in P.state.load("staged.jsonl", [])
                                      if c.get("device") != device and not any(from_device(e["ref"]) for e in c["evidence"])])
        up = P.state.load(ingest.UPLOADS, {})
        P.state.save(ingest.UPLOADS, {k: v for k, v in up.items() if not k.startswith(device + "/")})
    return {"removed": removed, "edited": edited, "commit": commit, "blobs": len(bad)}


def _with_sources(text, keep):
    fm, body, _ = notes.split(text)
    import yaml
    meta = yaml.safe_load(fm) or {}
    meta["sources"] = keep
    return notes.join(yaml.safe_dump(meta, sort_keys=False, allow_unicode=True, width=10 ** 6), body)
