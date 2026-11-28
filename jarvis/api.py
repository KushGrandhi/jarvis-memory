"""The edge API over HTTP (hosted-design rev 3.1, migration step 1).

A thin FastAPI shell over today's jarvisd: every route calls the same `daemon.handle`
the unix socket uses, under the same single lock, so behaviour is identical and there is
still one writer. Routes are sync `def` (FastAPI runs them in a thread pool) because the
work under them is blocking SQLite and model calls. Run with ONE worker only:
`jarvis serve-http` asserts that by taking the jarvisd single-writer lock.

Read-only MCP tools are mounted at /mcp for clients that can't run hooks.
Auth: `Authorization: Bearer <token>` on every route (one shared token in this step;
per-device tokens come in migration step 5).
"""
import contextlib
import hmac
import json
import os
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel

from . import daemon, index, version

API_VERSION = "1"
MIN_EDGE = "0.1.0"       # edges older than this get 426 + an upgrade line (raise it deliberately)
FORMAT_VERSION = 1       # vault/derived format; a replica with older code refuses to serve a newer one


def _ver(v):
    try:
        return tuple(int(x) for x in str(v).split(".")[:3])
    except ValueError:
        return (0,)


class ContextReq(BaseModel):
    kind: Literal["session", "prompt"]
    prompt: str = ""
    cwd: str = ""                      # as the device sees it (already resolved there)
    git_root: Optional[str] = None     # the device's repo root for cwd, if any
    home: Optional[str] = None         # the device's home folder
    device: Optional[str] = None       # the device's id (device-qualified project paths)
    search_cmd: Optional[str] = None   # the command the model runs on that device to search
    harness: Optional[str] = None
    edge_version: Optional[str] = None
    session_id: Optional[str] = None
    full_text: bool = False
    hints: bool = False


class ContextResp(BaseModel):
    block: str


class Hit(BaseModel):
    path: str
    name: str
    text: str
    score: float


def _hits(state, q, k):
    from . import rerank
    conf = rerank.settings()
    with state.lock:
        results, _ = index.search(state.db, q, k=rerank.pool_size(k, conf))
    results, _ = rerank.rerank(q, results, k, conf=conf)  # a network call: outside the lock
    out = []
    for r in results:
        r = r if isinstance(r, dict) else dict(r)
        out.append(Hit(path=str(r.get("path", "")), name=str(r.get("name") or r.get("title") or ""),
                       text=str(r.get("text") or r.get("snippet") or "")[:1200], score=float(r.get("score") or 0)))
    return out


def write_ports(cfg):
    """The ports uploads, tokens and purge need (state, lock, blobs, vault, tokens)."""
    from .adapters.fs import HashedFileTokens
    from .curator import local_ports
    p = local_ports(cfg)
    p.tokens = HashedFileTokens(p.state, p.lock)
    return p


def create_app(state, token=None, wp=None):
    """`state` is a started daemon.State. `token`: the legacy shared token (this machine's own
    hooks); device tokens come from the TokenStore. `token=None` and no devices: auth off (tests)."""
    from mcp.server.fastmcp import FastMCP
    from .client import device_id
    from .services import ingest
    wp = wp or write_ports(state.cfg)
    local_device = device_id()

    def who(authorization):
        """-> the device a bearer token belongs to, or None."""
        given = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
        dev = wp.tokens.device_for(given)
        if dev:
            return dev
        if token is not None and given and hmac.compare_digest(given.encode(), token.encode()):
            return local_device  # this machine's own hooks
        if token is None and not wp.tokens.devices():
            return local_device  # auth off: tests only
        return None

    mcp = FastMCP("jarvis", stateless_http=True)
    mcp.settings.streamable_http_path = "/"

    @mcp.tool()
    async def search_memory(query: str, k: int = 5) -> str:
        """Search Kush's memory (notes, session episodes, past exchanges). Returns JSON hits."""
        from starlette.concurrency import run_in_threadpool
        # a worker thread: reranking waits on a network call, and FastMCP runs sync tools on the event loop
        hits = await run_in_threadpool(_hits, state, query, min(max(k, 1), 20))
        return json.dumps([h.model_dump() for h in hits])

    @mcp.tool()
    def get_rules(cwd: str = "") -> str:
        """Kush's rules and core notes for a working folder, as Jarvis injects them at session start."""
        # an MCP client searches with the search_memory tool, not this machine's CLI path
        return str(daemon.handle(state, {"op": "session", "cwd": cwd, "search_cmd": "search_memory"}))

    mcp_app = mcp.streamable_http_app()

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="Jarvis edge API", version=API_VERSION, lifespan=lifespan)

    def auth(authorization: str = Header(default="")):
        dev = who(authorization)
        if dev is None:
            raise HTTPException(status_code=401, detail="bad, missing or revoked token")
        return dev

    @app.middleware("http")
    async def mcp_auth(request, call_next):
        if request.url.path.startswith("/mcp") and who(request.headers.get("authorization", "")) is None:
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "bad, missing or revoked token"}, status_code=401)
        return await call_next(request)

    UPGRADE = ("⚠ Jarvis: this edge is older than the server supports (min {m}); run `jarvis-edge update`.\n")

    def too_old(v):
        return v is not None and _ver(v) < _ver(MIN_EDGE)

    def machine(authorization):
        given = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
        return token is not None and bool(given) and hmac.compare_digest(given.encode(), token.encode())

    @app.post("/v1/context", response_model=ContextResp, responses={426: {"description": "edge too old"}})
    def context(req: ContextReq, device: str = Depends(auth), authorization: str = Header(default="")):
        if too_old(req.edge_version):
            from fastapi.responses import JSONResponse
            return JSONResponse({"upgrade_required": True, "min_edge": MIN_EDGE,
                                 "block": UPGRADE.format(m=MIN_EDGE) if req.kind == "session" else ""},
                                status_code=426)
        body = req.model_dump(exclude={"kind"})
        if body.get("git_root") is not None or body.get("home") is not None or body.get("device") is not None:
            # a device token decides which device this is, not the request; this machine's own token
            # (its local edge, a replica answering for it) may name the device it asks for
            if not (machine(authorization) and body.get("device")):
                body["device"] = device
        return ContextResp(block=str(daemon.handle(state, {"op": req.kind, **body})))

    @app.post("/v1/capture", responses={409: {"description": "prefix mismatch: restart the chain at offset 0"},
                                         403: {"description": "excluded folder"}, 426: {"description": "edge too old"}})
    async def capture(request: Request, device: str = Depends(auth),
                      x_jarvis_session: str = Header(...), x_jarvis_harness: str = Header("claude"),
                      x_jarvis_offset: int = Header(...), x_jarvis_prefix_sha256: str = Header(...),
                      x_jarvis_cwd: Optional[str] = Header(None), x_jarvis_git_root: Optional[str] = Header(None),
                      x_jarvis_home: Optional[str] = Header(None),
                      x_jarvis_edge_version: Optional[str] = Header(None)):
        """Append transcript bytes for (device, session). 409 = start a new chain at offset 0."""
        from fastapi.responses import JSONResponse
        if too_old(x_jarvis_edge_version):
            return JSONResponse({"upgrade_required": True, "min_edge": MIN_EDGE}, status_code=426)
        if getattr(state, "mode", "server") == "replica":
            return JSONResponse({"read_only": True, "detail": "a replica is read-only: upload to the server"},
                                status_code=503)
        from starlette.concurrency import run_in_threadpool
        from . import capture as cap
        data = await request.body()

        def go():
            return ingest.append(wp, device, x_jarvis_session, x_jarvis_harness, x_jarvis_offset,
                                 x_jarvis_prefix_sha256, data, x_jarvis_cwd, x_jarvis_git_root, x_jarvis_home,
                                 excluded=lambda d, c: cap.excluded_bytes(d, c))
        try:
            return await run_in_threadpool(go)
        except ingest.Conflict as e:
            return JSONResponse({"restart_chain": True, "server_size": e.server_size}, status_code=409)
        except ingest.Excluded:
            return JSONResponse({"excluded": True}, status_code=403)
        except ValueError as e:
            return JSONResponse({"detail": str(e)}, status_code=400)

    def admin(authorization: str = Header(default="")):
        """This machine's own token only (never a device token): maintenance calls."""
        given = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
        if token is None or not given or not hmac.compare_digest(given.encode(), token.encode()):
            raise HTTPException(status_code=403, detail="admin calls need this machine's own token")

    @app.post("/v1/admin/reindex", dependencies=[Depends(admin)])
    def reindex(full: bool = False):
        """One index pass now (the watcher does this every few seconds); full=True rebuilds."""
        with state.index_lock, state.lock:
            if full:
                index.reset(state.db)
            warn = index.ensure_model(state.db)
            return index.index(state.db, state.cfg.vault, use_vectors=not (warn and "unreachable" in warn))

    @app.get("/v1/admin/snapshot", dependencies=[Depends(admin)])
    def snapshot_now():
        """For a replica: derived exchanges + the typed index of cited blobs, as tar.gz."""
        from fastapi.responses import Response
        from . import replica
        from .adapters.fs import LocalBlobStore
        if getattr(state, "mode", "server") == "replica":
            raise HTTPException(status_code=403, detail="a replica has no snapshot to give")
        data = replica.snapshot(state.cfg, LocalBlobStore(state.cfg.blobs), index.derived_root(), FORMAT_VERSION)
        return Response(data, media_type="application/gzip")

    @app.post("/v1/admin/drain", dependencies=[Depends(admin)])
    def drain_now():
        """One mining + curation pass now (the scheduler does this every 15 minutes)."""
        from . import drain
        out = drain.drain(state.cfg, roots=())
        return json.loads(json.dumps(out, default=str))

    class LedgerReq(BaseModel):
        rel: str                    # the file's path inside the vault (same on every clone)
        sha256: str                 # the bytes the agent wrote
        session_id: Optional[str] = None
        tool: Optional[str] = None

    @app.post("/v1/ledger")
    def ledger(req: LedgerReq, device: str = Depends(auth)):
        """An agent on a device wrote a vault file: remember which bytes, so the commit that
        takes them in is attributed to that agent and session, not 'unknown'. If the file is
        already in this vault with those bytes (the server's own vault, or a pushed clone), it is
        committed now, before a later editor save can absorb it."""
        import hashlib as _h
        import time as _t
        from . import committer
        rel = os.path.normpath(req.rel)
        if rel.startswith("..") or os.path.isabs(rel):
            raise HTTPException(status_code=400, detail="rel must be inside the vault")
        full = os.path.join(state.cfg.vault, rel)
        os.makedirs(os.path.dirname(state.cfg.ledger), exist_ok=True)
        with open(state.cfg.ledger, "a") as f:
            f.write(json.dumps({"path": os.path.realpath(full), "sha256": req.sha256, "session_id": req.session_id,
                                "tool": req.tool, "device": device, "ts": _t.time()}) + "\n")
        committed = False
        if os.path.exists(full):
            with open(full, "rb") as fh:
                same = _h.sha256(fh.read()).hexdigest() == req.sha256
            if same:
                committed = bool(committer.commit(state.cfg, paths=[rel]))
        return {"recorded": True, "committed": committed}

    @app.get("/v1/search", response_model=list[Hit], dependencies=[Depends(auth)])
    def search(q: str, k: int = 5):
        return _hits(state, q, min(max(k, 1), 20))

    @app.get("/v1/status", dependencies=[Depends(auth)])
    def status():
        return {"api_versions": [API_VERSION], "min_edge": MIN_EDGE, "format_version": FORMAT_VERSION,
                "mode": getattr(state, "mode", "server"), "code": version.code_hash(),
                "warnings": list(state.warnings.values()), "pid": os.getpid()}

    app.mount("/mcp", mcp_app)
    return app


def serve(cfg=None, host="127.0.0.1", port=8765, token=None, mode="server"):
    """Run the HTTP front end as THE jarvisd (single writer, one worker)."""
    import uvicorn
    started = daemon.start(cfg, mode)
    if not started:
        raise SystemExit("another jarvisd holds the single-writer lock; stop it first")
    state, _stop, _single = started
    # the unix socket keeps working next to HTTP: same process, same lock, so a hook that
    # can't reach HTTP falls back to it and there is still exactly one writer
    import threading
    threading.Thread(target=daemon.serve_socket, args=(state,), daemon=True).start()
    uvicorn.run(create_app(state, token=token), host=host, port=port, workers=1, log_level="warning")


def spec():
    """The edge API contract as published (spec/openapi-v1.json): routes an edge may call."""
    from types import SimpleNamespace
    import threading
    fake = SimpleNamespace(cfg=SimpleNamespace(vault="/vault", blobs="/blobs", ledger=""), warnings={},
                           lock=threading.Lock(), index_lock=threading.Lock(), db=None, mode="server")
    wp = SimpleNamespace(tokens=SimpleNamespace(devices=lambda: [], device_for=lambda t: None))
    full = create_app(fake, token="x", wp=wp).openapi()
    full["paths"] = {p: v for p, v in full["paths"].items() if p.startswith("/v1/") and "/admin/" not in p}
    full["info"]["x-min-edge"], full["info"]["x-format-version"] = MIN_EDGE, FORMAT_VERSION
    return full
