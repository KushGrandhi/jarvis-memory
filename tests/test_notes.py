"""Rendered frontmatter must read back exactly (a stray YAML '...' once hid `sources`)."""
import pytest

from jarvis import notes


@pytest.mark.parametrize("desc", ["plain words", "Kush — dev; Hinglish", "a: colon", "'quoted'", "x #hash", "yes"])
def test_render_round_trips(desc):
    text = notes.render("n", desc, "Body.\n", rule=True, core=True, sources=["sha256:" + "a" * 64 + "#u1"])
    m = notes.meta(text)
    assert m == {"name": "n", "description": desc, "rule": True, "core": True, "sources": ["sha256:" + "a" * 64 + "#u1"]}
    assert "\\u" not in text
