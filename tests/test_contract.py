"""Step 7: the published edge contract (spec/) is what the server serves, and the privacy
filter gives the golden answers every edge must also give."""
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, "spec")


def test_published_spec_matches_the_server():
    pytest.importorskip("fastapi")
    from jarvis import api
    published = json.load(open(os.path.join(SPEC, "openapi-v1.json")))
    assert json.loads(json.dumps(api.spec(), sort_keys=True)) == published, \
        "the edge API changed: regenerate spec/openapi-v1.json (jarvis spec) and bump the version if it breaks edges"


def test_privacy_filter_golden_cases(vault, monkeypatch):
    from jarvis import capture
    fx = json.load(open(os.path.join(SPEC, "privacy-fixtures.json")))
    os.makedirs(os.environ["JARVIS_HOME"], exist_ok=True)
    with open(os.path.join(os.environ["JARVIS_HOME"], "config.json"), "w") as f:
        json.dump({"vault": vault.vault, "exclude_cwds": fx["exclude_cwds"]}, f)
    for case in fx["cases"]:
        data = "".join(json.dumps(x) + "\n" for x in case["lines"]).encode()
        assert capture.excluded_bytes(data, case["cwd"]) is case["excluded"], case["name"]


def test_old_edge_gets_426_and_an_upgrade_line(vault):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from jarvis import api, daemon
    state, stop, single = daemon.start(vault)
    try:
        with TestClient(api.create_app(state, token="t")) as c:
            h = {"Authorization": "Bearer t"}
            r = c.post("/v1/context", json={"kind": "session", "edge_version": "0.0.1"}, headers=h)
            assert r.status_code == 426 and "jarvis-edge update" in r.json()["block"]
            ok = c.post("/v1/context", json={"kind": "session", "edge_version": api.MIN_EDGE}, headers=h)
            assert ok.status_code == 200
            st = c.get("/v1/status", headers=h).json()
            assert st["min_edge"] == api.MIN_EDGE and st["format_version"] == api.FORMAT_VERSION
    finally:
        stop.set()
        single.close()


def test_edge_one_version_behind_still_works(vault):
    """Skew: an edge at the oldest supported version sends the v1 shape it knew (no newer
    optional fields) and the server answers normally."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from jarvis import api, daemon
    state, stop, single = daemon.start(vault)
    try:
        with TestClient(api.create_app(state, token="t")) as c:
            r = c.post("/v1/context", json={"kind": "session", "cwd": "/x", "edge_version": api.MIN_EDGE},
                       headers={"Authorization": "Bearer t"})
            assert r.status_code == 200 and r.json()["block"].startswith("<jarvis-memory")
    finally:
        stop.set()
        single.close()
