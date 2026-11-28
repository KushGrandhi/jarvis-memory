import { useParamState, useQuery } from "aurora/kit";
import { day } from "./roles";

type Commit = { sha: string; ts: string; subject: string; actor: string; reason: string; guard: string; n_files: number };
type Change = { status: string; path: string; name: string | null; role: string | null };

const VERB: Record<string, string> = { A: "added", M: "changed", D: "deleted", R: "renamed" };

/** The vault's git log: every write Jarvis (or you) made, why, and what the guard decided. */
export default function HistoryTab() {
  const commits = useQuery<Commit>("history");
  const changes = useQuery<Change>("commit_changes");
  const [sha, setSha] = useParamState<string>("commit");
  const [, setPick] = useParamState<string>("pick");
  const cur = commits.find((c) => c.sha === sha) ?? commits[0];

  return (
    <div className="grid gap-8 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <div className="max-h-[640px] overflow-auto pl-3"><ol className="relative flex flex-col border-l border-hair pl-6">
        {commits.map((c) => (
          <li key={c.sha} className="relative py-2.5">
            <span className={`absolute -left-[29px] top-4 h-2.5 w-2.5 rounded-full ring-4 ring-page ${c.guard ? "bg-[var(--s1)]" : c.actor === "curator" || c.actor === "miner" ? "bg-[var(--s3)]" : "bg-muted"}`} />
            <button onClick={() => setSha(c.sha)} className={`text-left ${c.sha === cur?.sha ? "" : "opacity-75 hover:opacity-100"}`}>
              <span className="font-mono text-[11px] text-muted">{day(c.ts)} · {c.actor} · {c.n_files} file{c.n_files === 1 ? "" : "s"}</span>
              <span className={`block leading-snug ${c.sha === cur?.sha ? "font-semibold" : ""}`}>{c.reason && c.reason !== "file change detected" ? c.reason : c.subject}</span>
            </button>
          </li>
        ))}
      </ol></div>
      {cur && (
        <div className="flex flex-col gap-4">
          <p className="font-mono text-[11px] uppercase tracking-wider text-muted">{cur.sha} · {day(cur.ts)}</p>
          <h3 className="font-display text-3xl leading-tight tracking-tight">{cur.subject}</h3>
          <dl className="grid grid-cols-[6rem_minmax(0,1fr)] gap-y-2 text-sm">
            <dt className="text-muted">who</dt><dd>{cur.actor}</dd>
            <dt className="text-muted">why</dt><dd>{cur.reason || "—"}</dd>
            {cur.guard && (<><dt className="text-muted">guard</dt><dd className="text-[var(--s1)]">{cur.guard}</dd></>)}
          </dl>
          <ul className="flex flex-col gap-1.5">
            {changes.map((ch, i) => (
              <li key={i} className="grid grid-cols-[5rem_minmax(0,1fr)] gap-2 text-sm">
                <span className={`font-mono text-xs ${ch.status === "D" ? "text-bad" : ch.status === "A" ? "text-good" : "text-muted"}`}>{VERB[ch.status] ?? ch.status}</span>
                {ch.name ? <button onClick={() => setPick(ch.path)} className="text-left hover:underline break-all">{ch.name}</button>
                  : <span className="break-all text-ink-2">{ch.path}</span>}
              </li>
            ))}
          </ul>
          <p className="font-mono text-[11px] text-muted">Full diff: git -C ~/vault show {cur.sha}</p>
        </div>
      )}
    </div>
  );
}
