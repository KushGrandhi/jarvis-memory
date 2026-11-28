"""The trust guard (design §4.2): who may produce a note flagged `core` or `rule`.

Only the Jarvis pipeline may, and only when every cited source is text Kush typed.
Anyone else (Claude Code, other agents, scripts, editors) may still edit a flagged
note, but the result is unflagged unless it is byte-identical to a note already
committed (an unchanged file, or a pure rename). Editing flagged content therefore
demotes it; the curator can re-promote it from Kush's own words.

Known residual risks (any process running as Kush can do these; there is no OS
boundary on one user account): claim a pipeline actor by importing this package,
commit with raw git, or forge a transcript blob. Claude Code deny rules on
~/.jarvis and the transcript folders narrow this for Write/Edit, not for Bash.
Whether a note faithfully reflects its cited words is the curator's job (an LLM
with no tools), not something this guard can check.
"""
import functools
import re

from . import blobs, notes, trust
from .core import sources

PIPELINE_ACTORS = {"curator", "migrate", "purge"}  # purge only removes sources; the rest must still verify
SOURCE_REF = sources.SOURCE_REF


def verify_sources(text, blobs_dir):
    """-> (ok, reason, sessions). Every ref must resolve to a Kush-typed entry."""
    return sources.verify(text, lambda digest: _typed_index(blobs_dir, digest))


@functools.lru_cache(maxsize=64)
def _typed_index(blobs_dir, digest):
    """entry_id -> (session, text) for every Kush-typed entry of a blob (parsed once)."""
    data = blobs.get(blobs_dir, digest)
    if data is None:
        return None
    return typed_entries(data)


def typed_entries(data):
    """entry_id -> (session, text) for every Kush-typed, non-pasted entry of transcript bytes."""
    from . import render
    lines = data.decode("utf-8", "replace").split("\n")  # not splitlines(): U+2028 is not a record break
    if any('"session_meta"' in line for line in lines[:5]):  # a Codex rollout: entry ids are L<n>
        found = ((v, eid, sess, text) for v, eid, sess, text, _ in render.codex_entries(lines))
    else:
        found = trust.entries(lines)
    # a paste is Kush's message but not Kush's words: it can't back core or a rule
    return {eid: (sess, text) for v, eid, sess, text in found if v == trust.TYPED and not render.is_paste(text)}


def check(new, actor, blobs_dir, unchanged=False):
    """-> (text_to_commit, notes_for_trailer). `unchanged`: these exact bytes are
    already committed somewhere in HEAD (an untouched file or a pure rename)."""
    flags = [k for k in notes.FLAGS if notes.flag(new, k)]
    if not flags or unchanged:
        return new, []
    what = "/".join(flags)
    if actor in PIPELINE_ACTORS:
        ok, why, _ = verify_sources(new, blobs_dir)
    else:
        ok, why = False, f"actor {actor} may not write flagged notes"
    if ok:
        return new, [f"Guard: accepted {what} ({why})"]
    return notes.strip_flags(new), [f"Guard: refused {what} ({why})"]
