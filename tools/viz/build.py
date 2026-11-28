"""Assemble the Jarvis aurora view from design/ and data/, and send it to aurora (localhost:4317)."""
import json, os, urllib.request, urllib.error
HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, "data")
files = {f: open(os.path.join(HERE, "design", f)).read() for f in sorted(os.listdir(os.path.join(HERE, "design")))}
_inj = [json.loads(l) for l in open(os.path.join(D, "injections.ndjson"))]
n_inj = len(_inj)
_hist = [json.loads(l) for l in open(os.path.join(D, "history.ndjson"))]
latest_sha = max(_hist, key=lambda r: r["ts"])["sha"] if _hist else None
latest_inj = max(_inj, key=lambda r: r["ts"] or "")["inj"] if _inj else 0
ds = {k: os.path.join(D, k + ".ndjson") for k in ("notes", "links", "chunks", "injections", "injection_hits", "history", "changes")}
Q = {
 "totals": "SELECT count(*) FILTER (WHERE role IN ('rule','core rule')) AS rules, count(*) FILTER (WHERE role IN ('fact','core')) AS facts, count(*) FILTER (WHERE role='episode') AS episodes, count(*) FILTER (WHERE role='exchange') AS exchanges, (SELECT count(*) FROM injections) AS injections, (SELECT sum(chars) FROM injections) AS injected_chars, (SELECT count(*) FROM history) AS commits FROM notes",
 "graph_nodes": "SELECT n.path, n.name, n.role, n.scope, n.description, n.active, coalesce(u.times, 0) AS times_injected FROM notes n LEFT JOIN (SELECT target, count(*) AS times FROM injection_hits GROUP BY 1) u ON u.target = n.path WHERE n.role <> 'exchange' ORDER BY n.path",
 "graph_edges": "SELECT DISTINCT src, dst FROM links",
 "picked_note": "SELECT path, name, role, scope, description, body, quote, sources, strftime(updated::TIMESTAMPTZ, '%Y-%m-%d %H:%M') AS updated, superseded_by, active FROM notes WHERE path = $pick",
 "picked_use": "SELECT count(*) AS times, strftime(max(ts::TIMESTAMPTZ), '%Y-%m-%d %H:%M') AS last_ts FROM injection_hits WHERE target = $pick",
 "picked_links": "SELECT 'links to' AS dir, l.dst AS other, n.name, n.role FROM links l JOIN notes n ON n.path = l.dst WHERE l.src = $pick UNION SELECT 'linked from' AS dir, l.src AS other, n.name, n.role FROM links l JOIN notes n ON n.path = l.src WHERE l.dst = $pick",
 "inj_list": "SELECT inj, strftime(ts::TIMESTAMPTZ, '%m-%d %H:%M') AS ts, event, prompt, chars, n_hits, project FROM injections ORDER BY ts DESC",
 "inj_hits": "SELECT h.rank, h.target, n.name, n.role, n.description FROM injection_hits h JOIN notes n ON n.path = h.target WHERE h.inj = coalesce($inj, (SELECT inj FROM injections ORDER BY ts DESC LIMIT 1)) ORDER BY h.rank",
 "top_injected": "SELECT n.name, n.role, count(*) AS times, h.target FROM injection_hits h JOIN notes n ON n.path = h.target GROUP BY ALL ORDER BY times DESC LIMIT 15",
 "inj_daily": "SELECT strftime(ts::TIMESTAMPTZ, '%Y-%m-%d') AS day, count(*) AS prompts, avg(chars) AS avg_chars, avg(CASE WHEN n_hits = 0 THEN 1 ELSE 0 END) AS empty_share FROM injections WHERE event = 'UserPromptSubmit' GROUP BY 1 ORDER BY 1",
 "history": "SELECT sha, strftime(ts::TIMESTAMPTZ, '%Y-%m-%d %H:%M') AS ts, subject, actor, reason, guard, n_files FROM history ORDER BY ts DESC",
 "commit_changes": "SELECT c.status, c.path, n.name, n.role FROM changes c LEFT JOIN notes n ON n.path = c.path WHERE c.sha = coalesce($commit, (SELECT sha FROM history ORDER BY ts DESC LIMIT 1)) ORDER BY c.status, c.path",
 "search": """WITH terms AS (SELECT DISTINCT t FROM (SELECT unnest(string_split(lower(trim($q)), ' ')) AS t) WHERE length(t) > 2),
 scored AS (SELECT c.path, c.heading, c.text, sum((length(lower(c.text)) - length(replace(lower(c.text), t, ''))) / length(t)) AS score,
   min(nullif(instr(lower(c.text), t), 0)) AS at FROM chunks c, terms GROUP BY c.path, c.heading, c.text, c.ord)
 SELECT s.path, n.name, n.role, s.heading, substr(s.text, greatest(1, coalesce(s.at, 1) - 80), 320) AS snippet, s.score,
   coalesce(u.times, 0) AS times_injected
 FROM scored s JOIN notes n ON n.path = s.path LEFT JOIN (SELECT target, count(*) AS times FROM injection_hits GROUP BY 1) u ON u.target = s.path
 WHERE s.score > 0 ORDER BY s.score DESC LIMIT 15""",
}
view = {
 "v": 2, "id": "jarvis", "title": "What Jarvis knows about you",
 "summary": "Jarvis v0.9's memory: every note, what was injected into Claude, every change, and a search playground.",
 "palette": {"page": "#f3eee4", "ink": "#1c1915", "accent": "#b5452c",
             "series": ["#b5452c", "#946a10", "#2f6e72", "#6a5a93", "#8c867b"]},
 "fonts": {"display": "Instrument Serif", "body": "IBM Plex Sans", "mono": "IBM Plex Mono"},
 "datasets": ds,
 "queries": {k: {"sql": v} for k, v in Q.items()},
 "params": {
   "pick": {"type": "select", "label": "Memory", "options": {"query": "graph_nodes", "field": "path"}, "default": "Claude/home/discriminator-review-rule.md"},
   "inj": {"type": "number", "label": "Injection", "min": 0, "max": max(0, n_inj - 1), "step": 1, "default": latest_inj},
   "commit": {"type": "select", "label": "Change", "options": {"query": "history", "field": "sha"}, "default": latest_sha},
   "q": {"type": "search", "label": "Search", "default": "discriminator rule"},
 },
 "sections": [{"id": "page", "layout": "grid", "items": [{"id": "app", "span": 12, "c": {
   "type": "design", "framework": "react", "display": "page", "data": list(Q), "files": files}}]}],
}
import sys
if "--hosted" in sys.argv:
    def load(n): return [json.loads(l) for l in open(os.path.join(D, n + ".ndjson"))]
    data = {k: load(k) for k in ds}
    for n in data["notes"]: n["body"] = n["body"][:1500 if n["role"] == "exchange" else 4000]
    for c in data["chunks"]: c["text"] = c["text"][:600]
    for r in data["injections"]: r.pop("hits", None)
    data["injection_hits"] = [{"inj": h["inj"], "rank": h["rank"], "target": h["target"], "ts": h["ts"]} for h in data["injection_hits"]]
    view["datasets"] = {k: {"inline": v} for k, v in data.items()}
    c = json.load(open(os.path.expanduser("~/.claude.json")))["mcpServers"]["aurora"]
    H = dict(c.get("headers", {})); H.update({"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    def rpc(method, params, sid=None, i=1):
        h = dict(H)
        if sid: h["mcp-session-id"] = sid
        r = urllib.request.urlopen(urllib.request.Request(c["url"], json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}).encode(), h), timeout=180)
        return r.headers.get("mcp-session-id"), r.read().decode()
    sid, _ = rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "jarvis-viz", "version": "0.1"}})
    _, out = rpc("tools/call", {"name": "render", "arguments": {"view": view}}, sid, 2)
    print(out[:3000])
    sys.exit(0)
req = urllib.request.Request("http://localhost:4317/api/views", json.dumps({"view": view}).encode(), {"Content-Type": "application/json"})
try:
    print(urllib.request.urlopen(req, timeout=60).read().decode()[:3000])
except urllib.error.HTTPError as e:
    print(e.code, e.read().decode()[:3000])

# replacing a view keeps the screen's current param values: reset the pickers to the newest items
for name, value in (("inj", latest_inj), ("commit", latest_sha)):
    r = urllib.request.Request("http://localhost:4317/api/views/jarvis/params", json.dumps({"name": name, "value": value}).encode(), {"Content-Type": "application/json"})
    urllib.request.urlopen(r, timeout=30).read()
