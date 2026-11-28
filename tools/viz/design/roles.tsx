// One colour per kind of memory, used everywhere in the view.
export const ROLE_COLOR: Record<string, string> = {
  "core rule": "var(--s1)",
  rule: "var(--s1)",
  core: "var(--s2)",
  fact: "var(--s3)",
  episode: "var(--s4)",
  exchange: "var(--s5)",
  decision: "var(--s2)",
};
export const roleColor = (r: string) => ROLE_COLOR[r] ?? "var(--s5)";

export function RoleTag({ role }: { role: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 font-mono text-[11px] uppercase tracking-wider" style={{ color: roleColor(role) }}>
      <span className="inline-block h-2 w-2 rounded-full" style={{ background: roleColor(role) }} />
      {role}
    </span>
  );
}

export const day = (iso?: string | null) => (iso ? String(iso).slice(0, 16).replace("T", " ") : "");
