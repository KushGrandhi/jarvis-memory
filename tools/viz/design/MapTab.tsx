import { useParamState, useQuery, fmt } from "aurora/kit";
import * as d3 from "d3";
import { useMemo, useState } from "react";
import { RoleTag, day, roleColor } from "./roles";

type Node = { path: string; name: string; role: string; scope: string; description: string; times_injected: number; active: boolean };
type Edge = { src: string; dst: string };
type Picked = { path: string; name: string; role: string; scope: string; description: string; body: string; quote: string; sources: number; updated: string; superseded_by: string | null; active: boolean };
type Use = { times: number; last_ts: string | null };
type Link = { dir: string; other: string; name: string; role: string };

const W = 760, H = 520;
const ROLES = ["rule", "core", "fact", "episode"];

/** The memory as a map: rules, core notes, facts and session episodes, linked where notes link. */
export default function MapTab() {
  const nodes = useQuery<Node>("graph_nodes");
  const edges = useQuery<Edge>("graph_edges");
  const picked = useQuery<Picked>("picked_note")[0];
  const use = useQuery<Use>("picked_use")[0];
  const links = useQuery<Link>("picked_links");
  const [pick, setPick] = useParamState<string>("pick");
  const [show, setShow] = useState<Record<string, boolean>>({ rule: true, core: true, fact: true, episode: true });
  const [hover, setHover] = useState<string | null>(null);

  const max = Math.max(1, ...nodes.map((n) => n.times_injected));
  function size(n: any) { return 4 + 10 * Math.sqrt((n.times_injected || 0) / max); }
  const layout = useMemo(() => {
    const ns = nodes.map((n) => ({ ...n, id: n.path })) as any[];
    const ids = new Set(ns.map((n) => n.id));
    const es = edges.filter((e) => ids.has(e.src) && ids.has(e.dst)).map((e) => ({ source: e.src, target: e.dst }));
    // rules pulled to the centre, episodes to the rim: the instructions sit in the middle of the memory
    const ring = (n: any) => (n.role.includes("rule") ? 70 : n.role === "core" ? 120 : n.role === "fact" ? 175 : 245);
    const sim = d3.forceSimulation(ns)
      .force("link", d3.forceLink(es).id((d: any) => d.id).distance(50).strength(0.15))
      .force("charge", d3.forceManyBody().strength(-60))
      .force("radial", d3.forceRadial(ring, 0, 0).strength(0.7))
      .force("collide", d3.forceCollide((d: any) => size(d) + (d.role === "episode" ? 3 : 9)))
      .stop();
    for (let i = 0; i < 400; i++) sim.tick();
    // fit the drawing to its content, with room for labels on the right
    const xs = ns.map((n) => n.x), ys = ns.map((n) => n.y);
    const box = ns.length ? [Math.min(...xs) - 20, Math.min(...ys) - 20, Math.max(...xs) - Math.min(...xs) + 190, Math.max(...ys) - Math.min(...ys) + 40] : [-W / 2, -H / 2, W, H];
    return { ns, es, box };
  }, [nodes, edges]);

  const visible = (n: any) => show[n.role.includes("rule") ? "rule" : n.role] !== false;
  const focus = hover ?? pick;

  return (
    <div className="grid gap-8 md:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
      <div>
        <div className="mb-3 flex flex-wrap items-center gap-4">
          {ROLES.map((r) => (
            <button key={r} onClick={() => setShow({ ...show, [r]: !show[r] })} className={`transition-opacity ${show[r] ? "" : "opacity-35"}`}>
              <RoleTag role={r} />
            </button>
          ))}
          <span className="font-mono text-[11px] text-muted">size = times injected · click a dot</span>
        </div>
        <svg viewBox={layout.box.join(" ")} className="w-full h-auto">
          {[70, 120, 175, 245].map((r) => <circle key={r} r={r} fill="none" className="stroke-hair" strokeDasharray="2 5" />)}
          {layout.es.map((e: any, i: number) => {
            const lit = focus && (e.source.id === focus || e.target.id === focus);
            if (!visible(e.source) || !visible(e.target)) return null;
            return <line key={i} x1={e.source.x} y1={e.source.y} x2={e.target.x} y2={e.target.y} stroke="currentColor" className={lit ? "text-ink" : "text-muted"} strokeOpacity={lit ? 0.8 : 0.22} strokeWidth={lit ? 1.4 : 0.8} />;
          })}
          {layout.ns.filter(visible).map((n: any) => (
            <g key={n.id} transform={`translate(${n.x},${n.y})`} className="cursor-pointer"
              onClick={() => setPick(n.id)} onMouseEnter={() => setHover(n.id)} onMouseLeave={() => setHover(null)}>
              <circle r={size(n)} fill={roleColor(n.role)} fillOpacity={n.active ? 0.9 : 0.25}
                stroke={n.id === pick ? "var(--ink)" : "var(--page)"} strokeWidth={n.id === pick ? 2.5 : 1.2} />
              {(n.role !== "episode" || n.id === focus) && (
                <text x={size(n) + 4} y={3.5} className="fill-ink-2 font-mono" fontSize={n.id === focus ? 13 : 10} fontWeight={n.id === focus ? 600 : 400}
                  paintOrder="stroke" stroke="var(--page)" strokeWidth={3}>{n.name.length > 30 ? n.name.slice(0, 29) + "…" : n.name}</text>
              )}
            </g>
          ))}
        </svg>
      </div>

      <aside className="md:border-l md:border-hair md:pl-8">
        {!picked ? <p className="text-muted">Pick a memory on the map.</p> : (
          <div className="flex flex-col gap-4">
            <div className="flex flex-wrap items-center gap-3">
              <RoleTag role={picked.role} />
              <span className="font-mono text-[11px] text-muted">{picked.scope}</span>
              {!picked.active && <span className="font-mono text-[11px] text-bad">replaced by {picked.superseded_by}</span>}
            </div>
            <h2 className="font-display text-3xl leading-tight tracking-tight break-words">{picked.name}</h2>
            <p className="text-ink-2">{picked.description}</p>
            {picked.quote && (
              <blockquote className="border-l-2 pl-4 italic text-ink" style={{ borderColor: roleColor(picked.role) }}>
                <span className="not-italic font-mono text-[11px] uppercase tracking-wider text-muted block mb-1">you said</span>
                “{picked.quote}”
              </blockquote>
            )}
            <div className="grid grid-cols-3 gap-3 font-mono text-xs text-muted">
              <div><b className="block font-display text-2xl text-ink">{fmt(use?.times ?? 0, "integer")}</b>times injected</div>
              <div><b className="block font-display text-2xl text-ink">{fmt(picked.sources ?? 0, "integer")}</b>sources</div>
              <div><b className="block text-sm text-ink mt-2">{day(use?.last_ts) || "never"}</b>last shown</div>
            </div>
            <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-lg bg-raised/70 p-4 font-mono text-xs leading-relaxed text-ink-2 ring-1 ring-hair">{picked.body}</pre>
            {links.length > 0 && (
              <div>
                <p className="font-mono text-[11px] uppercase tracking-wider text-muted mb-2">linked notes</p>
                <ul className="flex flex-col gap-1.5">
                  {links.map((l, i) => (
                    <li key={i}><button onClick={() => setPick(l.other)} className="text-left hover:underline">
                      <span className="font-mono text-[11px] text-muted mr-2">{l.dir}</span><span style={{ color: roleColor(l.role) }}>{l.name}</span>
                    </button></li>
                  ))}
                </ul>
              </div>
            )}
            <p className="font-mono text-[11px] text-muted break-all">{picked.path} · updated {day(picked.updated)}</p>
          </div>
        )}
      </aside>
    </div>
  );
}
