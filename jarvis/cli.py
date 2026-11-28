"""jarvis <command>

  init                         make the configured vault a Jarvis vault (idempotent)
  commit                       commit pending changes (actor from the Claude Code ledger, else unknown)
  audit                        strip core/rule from notes whose sources don't verify
  revert <sha>                 undo one commit, keeping later edits (emergency use)
  revert --by A [--since D]    undo every commit by actor A (emergency use)
  migrate <spec.json>          one-off: v1 notes to the Jarvis format
  daemon                       run jarvisd (launchd runs this)
  restart                      stop jarvisd and start it again with the current code
  off | on                     stop / resume adding memory to sessions (capture keeps running)
  status                       on/off, jarvisd pid and code, per-prompt hints, health
  index [--full]               reindex now (jarvisd normally does this)
  search <query> [--brief]     search the vault: matching text + absolute paths
  drain                        mine and curate now (jarvisd does this every 15 min)
  backup                       encrypted backup of vault + ~/.jarvis (launchd runs this daily)
  restore-test                 restore the latest backup to a temp dir and verify it
  ask <question>               the minimal local runner: a local model + Jarvis context
  install claude-code|codex|launchd    wire a harness / background jobs to Jarvis
  uninstall claude-code|launchd        undo it
  merge-driver %O %A %B %P ... git merge driver (configured by init)
"""
import argparse
import json
import os
import sys

from . import committer, config, merge, migrate


BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "jarvis")


def launchd_jobs():
    """(label, args, interval_seconds, keep_alive). Not installed by default: launchd
    jobs need a manual macOS privacy grant to read ~/Documents (see daemon.py)."""
    return [("com.jarvis.jarvisd", [sys.executable, BIN, "daemon"], None, True)]


SNIPPET_CHARS = 700


def format_hits(vault, hits, brief=False):
    """Search results a session can use without opening files: the absolute path (raw exchanges
    live outside the vault, under ~/.jarvis/derived) and the matching text. D0 J-after showed
    paths alone fail: sessions found the right notes but were not allowed to Read them."""
    from . import index
    if not hits:
        return "No matching notes."
    out = []
    for h in hits:
        path = index.abspath(vault, h["path"])
        if brief:
            out.append(f"{h['score']:.4f} {h['distance']} {path} > {h['heading']}")
            continue
        if h.get("explain"):
            e = h["explain"]
            fmt = lambda x: "-" if x is None else f"{x:.3f}" if isinstance(x, float) else str(x)  # noqa: E731
            out.append(f"[score {h['score']:.4f} | {e['fusion']} | meaning {fmt(e['semantic'])} (rank {fmt(e['vec_rank'])}) "
                       f"| keywords {fmt(e['keyword'])} (rank {fmt(e['kw_rank'])}) | scope boost {fmt(e['scope_boost'])}]")
        text = " ".join((h.get("text") or "").split())
        if len(text) > SNIPPET_CHARS:
            text = text[:SNIPPET_CHARS].rsplit(" ", 1)[0] + " ..."
        out.append(f"## {path} > {h['heading']}\n{text}\n")
    return "\n".join(out)


def restart(wait=10.0):
    """Stop the running jarvisd (by the pid it reports) and start a fresh one at the current code."""
    import json
    import signal
    import subprocess
    import time
    from . import client, version
    try:
        pid = json.loads(client.request("status", timeout=3) or "{}").get("pid")
    except (OSError, ValueError):
        pid = None
    if pid:
        os.kill(pid, signal.SIGTERM)
        t = time.time()
        while time.time() - t < wait:
            try:
                os.kill(pid, 0)
                time.sleep(0.2)
            except OSError:
                break
        else:
            return f"jarvisd (pid {pid}) did not stop within {wait:.0f} s"
    hook = os.path.join(os.path.dirname(BIN), "jarvis-context")
    subprocess.run([sys.executable, hook, "session"], input="{}", capture_output=True, text=True, timeout=30)
    try:
        st = json.loads(client.request("status", timeout=3) or "{}")
    except (OSError, ValueError):
        return "jarvisd stopped but did not come back; see ~/.jarvis/logs/jarvisd.log"
    ok = st.get("code") == version.code_hash()
    return (f"jarvisd restarted (pid {pid or '-'} -> {st.get('pid')}), code {st.get('code')}"
            + ("" if ok else f" but the repo has {version.code_hash()}"))


def status(cfg):
    import json
    from . import client, version
    lines = [f"memory: {'OFF (jarvis on to resume)' if client.is_off() else 'on'}",
             f"per-prompt hints: {'on' if config.raw().get('prompt_hints') else 'off'}"]
    try:
        st = json.loads(client.request("status", timeout=3) or "{}")
    except (OSError, ValueError):
        st = None
    if st is None:
        lines.append("jarvisd: not running (the next session start starts it)")
    else:
        code = st.get("code")
        stale = "" if code == version.code_hash() else f" - STALE, repo has {version.code_hash()}: jarvis restart"
        lines.append(f"jarvisd: pid {st.get('pid')}, code {code}{stale}")
        lines += [f"warning: {w}" for w in (st.get("warnings") or {}).values()]
    return "\n".join(lines)


def register_jobs():
    """The scheduled jobs every jarvisd front end runs (socket or HTTP)."""
    from . import backup, daemon, drain, remote
    daemon.JOBS.append(("backup", 3600, backup.due))
    daemon.JOBS.append(("push", 900, remote.push))  # vault -> its git remote (D0 safety net)
    if config.raw().get("episodes", {}).get("enabled"):  # episode notes + raw exchanges
        from . import episodes
        daemon.JOBS.append(("episodes", 900, episodes.run))
    if config.raw().get("miner", {}).get("enabled"):  # off until Kush turns it on
        daemon.JOBS.append(("miner", 900, drain.drain))  # sweep -> mine -> curate


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["merge-driver"]:
        return merge.driver(*argv[1:])
    ap = argparse.ArgumentParser(prog="jarvis", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("commit")
    sub.add_parser("audit")
    rv = sub.add_parser("revert")
    rv.add_argument("sha", nargs="?")
    rv.add_argument("--by", help="undo every commit by this actor")
    rv.add_argument("--since")
    rv.add_argument("--reason", default="undo")
    mg = sub.add_parser("migrate")
    mg.add_argument("spec")
    sub.add_parser("daemon")
    sub.add_parser("spec")
    sv = sub.add_parser("service")
    sv.add_argument("action", choices=["install", "uninstall", "status"])
    sv.add_argument("--host", default=None)
    sv.add_argument("--port", type=int, default=None)
    sv.add_argument("--mode", choices=["server", "replica"], default="server")
    hb = sub.add_parser("hub")
    hb.add_argument("action", choices=["init"])
    hb.add_argument("path", nargs="?")
    tk = sub.add_parser("token")
    tk.add_argument("action", choices=["add", "revoke", "list"])
    tk.add_argument("device", nargs="?")
    tk.add_argument("--purge", action="store_true", help="with revoke: undo everything that device contributed")
    sh = sub.add_parser("serve-http")
    sh.add_argument("--host", default="127.0.0.1")
    sh.add_argument("--port", type=int, default=8765)
    sh.add_argument("--mode", choices=["server", "replica"], default="server")
    sub.add_parser("restart", help="stop jarvisd and start it again with the current code")
    sub.add_parser("off")
    sub.add_parser("on")
    sub.add_parser("status")
    ix = sub.add_parser("index")
    ix.add_argument("--full", action="store_true")
    se = sub.add_parser("search")
    se.add_argument("query", nargs="+")
    se.add_argument("--brief", action="store_true", help="paths and scores only (debugging)")
    se.add_argument("--explain", action="store_true", help="show the signals behind each hit's score")
    se.add_argument("-k", type=int, default=5, help="number of notes to return")
    sub.add_parser("drain")
    sub.add_parser("backup")
    sub.add_parser("restore-test")
    ak = sub.add_parser("ask")
    ak.add_argument("question", nargs="+")
    ak.add_argument("--model", default="gemma3:1b")
    for name in ("install", "uninstall"):
        ins = sub.add_parser(name)
        ins.add_argument("target", choices=["claude-code", "codex", "launchd"])
        ins.add_argument("--codex", default="codex", help="codex binary (needs hooks support)")
        ins.add_argument("--codex-home")
        ins.add_argument("--local-model", action="store_true", help="codex runs a local model: paste full notes")
    a = ap.parse_args(argv)

    if a.cmd in ("off", "on"):  # must work even when the config is broken
        from . import client
        if a.cmd == "off":
            os.makedirs(os.path.dirname(client.off_path()), exist_ok=True)
            open(client.off_path(), "w").close()
            print("Jarvis is off: sessions get no memory until `jarvis on`. Capture keeps running.")
        else:
            if client.is_off():
                os.remove(client.off_path())
            print("Jarvis is on.")
        return 0
    cfg = config.load()
    if a.cmd == "init":
        committer.init(cfg.vault)
    elif a.cmd == "commit":
        print("\n".join(committer.commit(cfg)))
    elif a.cmd == "audit":
        print("\n".join(committer.audit(cfg)))
    elif a.cmd == "revert":
        if a.sha:
            print(committer.revert(cfg, a.sha, reason=a.reason))
        elif a.by:
            print(committer.revert_range(cfg, by_actor=a.by, since=a.since, reason=a.reason))
        else:
            ap.error("revert needs a sha or --by")
    elif a.cmd == "migrate":
        print("\n".join(migrate.run(cfg, a.spec)))
    elif a.cmd == "daemon":
        from . import daemon
        register_jobs()
        daemon.serve(cfg)
    elif a.cmd == "hub":  # the guarded vault hub (hosted-design step 8)
        from . import daemon, hub, remote
        print(hub.init(a.path or remote.url(), daemon.socket_path()))
    elif a.cmd == "service":  # keep the server running (launchd / systemd user unit)
        from . import service
        if a.action == "install":
            from urllib.parse import urlparse
            url = urlparse((config.raw().get("server") or {}).get("url") or "http://127.0.0.1:8765")
            print(service.install(a.host or url.hostname, a.port or url.port or 8765, a.mode))
        elif a.action == "uninstall":
            print(service.uninstall())
        print(service.status())
    elif a.cmd == "spec":  # print the published edge API contract
        from . import api
        print(json.dumps(api.spec(), indent=1, sort_keys=True))
    elif a.cmd == "token":  # device tokens for the HTTP edge API (hosted-design step 5)
        from .api import write_ports
        wp = write_ports(cfg)
        if a.action == "list":
            for d in wp.tokens.devices():
                print(f"{d['device']}\t{'revoked' if d['revoked'] else 'active'}")
        elif not a.device:
            ap.error("token add/revoke needs a device id")
        elif a.action == "add":
            print(wp.tokens.add(a.device))
            print(f"(shown once; put it in that device's token file)", file=sys.stderr)
        else:
            print("revoked" if wp.tokens.revoke(a.device) else "no such device")
            if a.purge:
                from .services import purge
                print(json.dumps(purge.purge(wp, a.device), indent=1))
    elif a.cmd == "serve-http":  # the HTTP edge API as THE jarvisd (hosted-design step 1)
        if a.mode == "replica":  # read-only follower: only the sync job, never mining or pushes
            from . import daemon as _d, replica as _r
            from .api import FORMAT_VERSION as _fv
            _d.JOBS.append(("replica_sync", 900, lambda c: _r.sync(c, _fv)))
            try:
                _r.sync(cfg, _fv)  # start from fresh data when the cloud is reachable
            except Exception as e:  # noqa: BLE001 - offline start: serve what we have
                print(f"replica: first sync failed ({e}); serving the last copy", file=sys.stderr)
        else:
            register_jobs()  # same background jobs as `jarvis daemon`: it IS the jarvisd
        try:
            from . import api
        except ImportError as e:  # server deps missing: keep memory up on the socket alone
            print(f"serve-http unavailable ({e}); running the socket daemon instead", file=sys.stderr)
            from . import daemon
            daemon.serve(cfg)
            return
        tok_file = os.path.join(config.home(), "api-token")
        token = open(tok_file).read().strip() if os.path.exists(tok_file) else None
        if token is None and a.host not in ("127.0.0.1", "localhost"):
            raise SystemExit(f"refusing to listen on {a.host} without a token in {tok_file}")
        api.serve(cfg, a.host, a.port, token, mode=a.mode)
    elif a.cmd == "restart":
        print(restart())
    elif a.cmd == "status":
        print(status(cfg))
    elif a.cmd in ("index", "search"):
        from . import daemon, index
        db = index.connect(daemon.db_path())
        warn = index.ensure_model(db)
        if a.cmd == "index":
            if a.full:
                index.reset(db)
            print(index.index(db, cfg.vault, use_vectors=warn is None or warn.startswith("index rebuilt")))
        else:
            from . import rerank
            q = " ".join(a.query)
            conf = rerank.settings()
            hits, vec = index.search(db, q, k=rerank.pool_size(a.k, conf), explain=a.explain)
            hits, _ = rerank.rerank(q, hits, a.k, conf=conf)
            if not vec:
                print("(embedder unavailable: keyword results only)")
            print(format_hits(cfg.vault, hits, brief=a.brief))
    elif a.cmd == "drain":
        from . import drain
        print(drain.drain(cfg))
    elif a.cmd == "backup":
        from . import backup
        print(backup.run(cfg))
    elif a.cmd == "restore-test":
        from . import backup
        print(backup.restore_test(cfg))
    elif a.cmd == "ask":
        from . import codex
        print(codex.ask(" ".join(a.question), model=a.model))
    elif a.cmd in ("install", "uninstall"):
        from . import install
        if a.target == "claude-code":
            print((install.install_claude_code if a.cmd == "install" else install.uninstall_claude_code)())
        elif a.target == "codex":
            from . import codex
            print(codex.install(a.codex, a.codex_home, a.local_model))
        elif a.cmd == "install":
            print(install.install_launchd(launchd_jobs()))
        else:
            install.uninstall_launchd([j[0] for j in launchd_jobs()])
    return 0
