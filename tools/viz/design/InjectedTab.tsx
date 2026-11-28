import { Bars, SearchTable, fmt, useParamState, useQuery } from "aurora/kit";
import { useState } from "react";
import { RoleTag, day, roleColor } from "./roles";

type Inj = { inj: number; ts: string; event: string; prompt: string; chars: number; n_hits: number; project: string };
type Hit = { rank: number; target: string; name: string; role: string; description: string };
type Top = { name: string; role: string; times: number; target: string };
type Daily = { day: string; prompts: number; avg_chars: number; empty_share: number };

/** Every time a hook put memory into Claude's context: what it chose, and how much it cost. */
export default function InjectedTab() {
  const list = useQuery<Inj>("inj_list");
  const hits = useQuery<Hit>("inj_hits");
  const top = useQuery<Top>("top_injected");
  const daily = useQuery<Daily>("inj_daily");
  const [inj, setInj] = useParamState<number>("inj");
  const [, setPick] = useParamState<string>("pick");
  const [mode, setMode] = useState<"one" | "top">("one");
  const cur = list.find((r) => r.inj === inj) ?? list[0];

  return (
    <div className="flex flex-col gap-10">
      {/* the cost over time: characters pushed into each prompt */}
      <section>
        <h3 className="font-display text-2xl tracking-tight">Characters added to each prompt, by day</h3>
        <p className="text-sm text-muted mt-1">Every character here is read by Claude before your message. Big and steady means noise.</p>
        <DailyBars rows={daily} />
      </section>

      <div className="flex gap-4 font-mono text-xs">
        <button onClick={() => setMode("one")} className={mode === "one" ? "text-ink underline underline-offset-4" : "text-muted"}>one prompt</button>
        <button onClick={() => setMode("top")} className={mode === "top" ? "text-ink underline underline-offset-4" : "text-muted"}>most injected memories</button>
      </div>

      {mode === "top" ? (
        <Bars rows={top} label={(r: Top) => `${r.name} · ${r.role}`} value="times" highlight={(r: Top) => r.role.includes("rule")} />
      ) : (
        <div className="grid gap-8 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
          <SearchTable rows={list} search={["prompt", "project", "event"]} onPick={(r: Inj) => setInj(r.inj)} picked={(r: Inj) => r.inj === cur?.inj}
            columns={[{ key: "ts", label: "When" }, { key: "prompt", label: "Your prompt" }, { key: "n_hits", label: "Hits", format: "integer" }, { key: "chars", label: "Chars", format: "integer" }]} />
          <div className="flex flex-col gap-4">
            {cur && (
              <>
                <p className="font-mono text-[11px] uppercase tracking-wider text-muted truncate">{cur.event === "SessionStart" ? "session start" : "prompt"} · {cur.ts} · {cur.project.split('/').filter(Boolean).slice(-2).join('/')}</p>
                <p className="font-display text-2xl leading-snug tracking-tight">{cur.prompt ? `“${cur.prompt}”` : "Session opened: rules and core notes loaded."}</p>
                <p className="font-mono text-sm text-ink-2">{fmt(cur.chars, "integer")} characters, {fmt(cur.n_hits, "integer")} memories</p>
              </>
            )}
            <ol className="flex flex-col gap-3">
              {hits.map((h) => (
                <li key={h.rank} className="grid grid-cols-[1.5rem_minmax(0,1fr)] gap-2">
                  <span className="font-mono text-xs text-muted pt-0.5">{h.rank}</span>
                  <button onClick={() => setPick(h.target)} className="text-left">
                    <span className="flex flex-wrap items-center gap-2"><span className="font-medium hover:underline" style={{ color: roleColor(h.role) }}>{h.name}</span><RoleTag role={h.role} /></span>
                    <span className="block text-sm text-ink-2 line-clamp-2">{h.description}</span>
                  </button>
                </li>
              ))}
              {hits.length === 0 && <li className="text-muted">Nothing injected for this prompt.</li>}
            </ol>
            <p className="font-mono text-[11px] text-muted">Clicking a memory selects it in the Memory map tab.</p>
          </div>
        </div>
      )}
    </div>
  );
}

function DailyBars({ rows }: { rows: Daily[] }) {
  const max = Math.max(1, ...rows.map((r) => r.avg_chars));
  const w = 760, h = 150, bw = Math.max(4, Math.min(28, (w - 40) / Math.max(1, rows.length) - 4));
  return (
    <svg viewBox={`0 0 ${w} ${h + 34}`} className="mt-4 w-full h-auto">
      {rows.map((r, i) => {
        const bh = (r.avg_chars / max) * h, x = 20 + i * (bw + 4);
        return (
          <g key={r.day}>
            <rect x={x} y={h - bh} width={bw} height={bh} rx={2} fill="var(--accent)" fillOpacity={0.75}><title>{`${r.day}: ${Math.round(r.avg_chars)} chars avg over ${r.prompts} prompts`}</title></rect>
            {(i === 0 || i === rows.length - 1 || i % Math.ceil(rows.length / 6) === 0) && (
              <text x={x + bw / 2} y={h + 16} textAnchor="middle" className="fill-muted font-mono" fontSize={10}>{r.day.slice(5)}</text>
            )}
          </g>
        );
      })}
      <text x={20} y={h + 32} className="fill-muted font-mono" fontSize={10}>peak {fmt(max, "integer")} chars per prompt</text>
    </svg>
  );
}
