/** Everything the engine changed in an upload, so nothing is altered without the user seeing it. */
export interface Change {
  column: string;
  change: string;
  count: number;
  examples: string[];
}

export function ChangeReport({ changes, notes }: { changes?: Change[]; notes?: string[] }) {
  if (!changes?.length && !notes?.length) {
    return <p className="text-[13px] text-muted">Nothing needed changing.</p>;
  }
  return (
    <ul className="space-y-2 text-[13px]">
      {notes?.map((n, i) => <li key={`note-${i}`} className="text-muted">{n}</li>)}
      {changes?.map((c, i) => (
        <li key={i} className={c.change.includes("ASSUMED") ? "p-2.5 rounded-md border border-warn/30 bg-warn-tint" : ""}>
          <span className="font-mono text-xs font-semibold">{c.column}</span>
          <span className="text-muted">: {c.change}{c.count > 0 ? ` (${c.count.toLocaleString()} ${c.count === 1 ? "value" : "values"})` : ""}</span>
          {c.examples.length > 0 && <span className="block text-xs text-subtle break-words">{c.examples.join("; ")}</span>}
        </li>
      ))}
    </ul>
  );
}
