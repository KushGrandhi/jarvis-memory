"""The visualizer exporter runs against a real Jarvis home (it once broke silently on a refactor)."""
import json
import os
import subprocess
import sys

from conftest import entry, note, write
from jarvis import blobs, committer, index

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_export_runs_and_carries_the_quote(vault, tmp_path):
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps(entry("u1", "from now on always use uv", session="s1")) + "\n")
    d = blobs.put(vault.blobs, str(t))
    write(os.path.join(vault.vault, "Claude", "home", "uv.md"),
          note("uv", "Use uv.\n", f"rule: true\nsources:\n  - sha256:{d}#u1\n"))
    committer.commit(vault, actor="curator", reason="seed")
    home = os.environ["JARVIS_HOME"]
    with open(os.path.join(home, "config.json"), "w") as f:
        json.dump({"vault": vault.vault}, f)
    db = index.connect(os.path.join(home, "index.db"))
    index.index(db, vault.vault, use_vectors=False)
    db.close()
    out = tmp_path / "viz"
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "viz", "export.py")], capture_output=True, text=True,
                       env=dict(os.environ, JARVIS_VIZ_OUT=str(out), HOME=str(tmp_path)))
    assert r.returncode == 0, r.stderr
    rows = [json.loads(line) for line in open(out / "notes.ndjson")]
    uv = next(x for x in rows if x["name"] == "uv")
    assert uv["role"] == "rule" and uv["quote"] == "from now on always use uv"
