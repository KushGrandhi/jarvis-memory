import { useParamState, useQuery, fmt } from "aurora/kit";
import { useEffect, useState } from "react";
import { RoleTag, roleColor } from "./roles";

type Res = { path: string; name: string; role: string; heading: string; snippet: string; score: number; times_injected: number };

/** Type what you'd ask Claude and see which memories match. Keyword match only: the live search also ranks by meaning. */
export default function SearchTab() {
  const [q, setQ] = useParamState<string>("q");
  const [draft, setDraft] = useState(q ?? "");
  const rows = useQuery<Res>("search");
  const [, setPick] = useParamState<string>("pick");
  useEffect(() => { const t = setTimeout(() => setQ(draft), 250); return () => clearTimeout(t); }, [draft]);
  const max = Math.max(1, ...rows.map((r) => r.score));

  return (
    <div className="flex flex-col gap-6">
      <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="e.g. qdrant docker, commit rules, airplay"
        className="w-full rounded-xl bg-raised/80 px-5 py-4 font-display text-2xl ring-1 ring-hair outline-none focus:ring-2 focus:ring-[var(--accent)]" />
      <p className="text-sm text-muted">
        Keyword match over all {""}notes and transcript pieces, ranked by how often your words appear. Jarvis's real search also matches by meaning (embeddings) and fuses both rankings; for the exact live result run <code className="font-mono text-ink-2">jarvis search {draft || "…"}</code>.
      </p>
      <ol className="flex flex-col gap-5">
        {rows.map((r, i) => (
          <li key={i} className="grid grid-cols-[3.5rem_minmax(0,1fr)] gap-4">
            <div className="pt-1">
              <div className="h-1.5 rounded-full bg-[var(--accent)]" style={{ width: `${(r.score / max) * 100}%` }} />
              <span className="font-mono text-[10px] text-muted">{fmt(r.score, "integer")} hits</span>
            </div>
            <button onClick={() => setPick(r.path)} className="text-left">
              <span className="flex flex-wrap items-center gap-2">
                <span className="font-medium hover:underline" style={{ color: roleColor(r.role) }}>{r.name}</span>
                <RoleTag role={r.role} />
                {r.times_injected > 0 && <span className="font-mono text-[11px] text-muted">shown {r.times_injected}×</span>}
              </span>
              {r.heading && <span className="block font-mono text-[11px] text-muted">{r.heading}</span>}
              <span className="block text-sm text-ink-2 line-clamp-3">{r.snippet}</span>
            </button>
          </li>
        ))}
        {(q ?? "").trim().length > 0 && rows.length === 0 && <li className="text-muted">No memory mentions those words.</li>}
      </ol>
    </div>
  );
}
