import { Surface, Tabs, fmt, useQuery } from "aurora/kit";
import { useState } from "react";
import MapTab from "./MapTab";
import InjectedTab from "./InjectedTab";
import HistoryTab from "./HistoryTab";
import SearchTab from "./SearchTab";

const TAB0 = "map";
type Totals = { rules: number; facts: number; episodes: number; exchanges: number; injections: number; injected_chars: number; commits: number };

/** Jarvis, opened up: what it remembers, what it put in front of Claude, what changed, and what a query finds. */
export default function App() {
  const t = useQuery<Totals>("totals")[0];
  const [tab, setTab] = useState(TAB0);
  return (
    <Surface kind="paper" className="min-h-screen bg-page text-ink">
      <div className="mx-auto max-w-6xl px-5 py-10 md:py-14">
        <header className="flex flex-col gap-6 md:flex-row md:items-end md:justify-between">
          <div className="max-w-2xl">
            <p className="font-mono text-xs uppercase tracking-[0.2em] text-muted">jarvis v0.9 · memory catalogue</p>
            <h1 className="mt-2 font-display text-5xl md:text-7xl leading-[0.95] tracking-tight">What Jarvis knows about you</h1>
            <p className="mt-4 text-ink-2">Every memory, where it came from, when Claude saw it, and how it changed. Rules are instructions Claude follows; everything else is background.</p>
          </div>
          {t && (
            <dl className="grid grid-cols-3 gap-x-6 gap-y-3 font-mono text-sm md:w-80">
              <Count n={t.rules} label="rules" tone="text-[var(--s1)]" />
              <Count n={t.facts} label="facts" tone="text-[var(--s3)]" />
              <Count n={t.episodes} label="sessions" tone="text-[var(--s4)]" />
              <Count n={t.exchanges} label="raw exchanges" tone="text-muted" />
              <Count n={t.injections} label="injections" tone="text-ink" />
              <Count n={t.commits} label="changes" tone="text-ink" />
            </dl>
          )}
        </header>
        <div className="mt-10">
          <Tabs
            tabs={[{ id: "map", label: "Memory map" }, { id: "inj", label: "What got injected" }, { id: "hist", label: "Change history" }, { id: "search", label: "Search playground" }]}
            value={tab} onChange={setTab}>
            {tab === "map" && <MapTab />}
            {tab === "inj" && <InjectedTab />}
            {tab === "hist" && <HistoryTab />}
            {tab === "search" && <SearchTab />}
          </Tabs>
        </div>
      </div>
    </Surface>
  );
}

function Count({ n, label, tone }: { n: number; label: string; tone: string }) {
  return (
    <div>
      <dd className={`font-display text-3xl leading-none ${tone}`}>{fmt(n, "integer")}</dd>
      <dt className="mt-1 text-[11px] uppercase tracking-wider text-muted">{label}</dt>
    </div>
  );
}
