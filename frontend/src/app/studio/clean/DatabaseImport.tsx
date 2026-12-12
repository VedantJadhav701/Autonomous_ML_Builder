"use client";

import { useState } from "react";
import { Database } from "lucide-react";
import { apiFetch, errorMessage } from "@/lib/api";
import { Button, inputClass, Notice, Panel } from "@/components/ui";

interface TableInfo {
  schema: string;
  table: string;
  columns: { name: string; type: string }[];
}

async function post(path: string, body: unknown) {
  const res = await apiFetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(errorMessage(data, res.status, "The database request failed."));
  return data;
}

export default function DatabaseImport({ onImport }: { onImport: (file: File, note: string) => void }) {
  const [open, setOpen] = useState(false);
  const [conn, setConn] = useState({ host: "", port: "5432", database: "", user: "", password: "", sslmode: "require" });
  const [tables, setTables] = useState<TableInfo[] | null>(null);
  const [selected, setSelected] = useState(0);
  const [skipped, setSkipped] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const credentials = () => ({ ...conn, port: Number(conn.port) || 5432 });
  const change = (key: keyof typeof conn) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => {
    setConn({ ...conn, [key]: e.target.value });
    setTables(null);  // different credentials: the old table list no longer applies
  };

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "The database request failed.");
    } finally {
      setBusy(false);
    }
  };

  const connect = (e: React.FormEvent) => {
    e.preventDefault();
    run(async () => {
      const data = await post("/connectors/postgres/tables", credentials());
      setTables(data.tables);
      setSelected(0);
      setSkipped([]);
      if (data.tables.length === 0) setError("Connected, but this user can't read any tables.");
    });
  };

  const current = tables?.[selected];
  const usable = current?.columns.filter(c => c.type !== "bytea") ?? [];
  const chosen = usable.filter(c => !skipped.includes(c.name)).map(c => c.name);

  const importTable = () =>
    run(async () => {
      if (!current) return;
      const data = await post("/connectors/postgres/import", {
        connection: credentials(),
        table_schema: current.schema,
        table: current.table,
        columns: chosen,
      });
      const note = data.sampled
        ? `Imported a random sample of ${data.rows.toLocaleString()} of ${data.total_rows.toLocaleString()} rows.`
        : `Imported all ${data.rows.toLocaleString()} rows.`;
      onImport(new File([data.csv], `${current.table}.csv`, { type: "text/csv" }), note);
      setConn(c => ({ ...c, password: "" }));  // done with it
      setTables(null);
      setOpen(false);
    });

  if (!open) {
    return (
      <Button variant="secondary" onClick={() => setOpen(true)}>
        <Database className="w-4 h-4" aria-hidden /> Import from a PostgreSQL database
      </Button>
    );
  }

  return (
    <Panel className="w-full" title="Import from PostgreSQL"
      description="Use a read-only database user. The password is used for this request only and never stored. The database must be reachable from the internet.">
      <div className="space-y-4">
        <form onSubmit={connect} className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <input className={inputClass} aria-label="Host" placeholder="Host (db.example.com)" value={conn.host} onChange={change("host")} required />
          <input className={inputClass} aria-label="Port" placeholder="Port" inputMode="numeric" value={conn.port} onChange={change("port")} />
          <input className={inputClass} aria-label="Database" placeholder="Database" value={conn.database} onChange={change("database")} required />
          <input className={inputClass} aria-label="User" placeholder="User" autoComplete="off" value={conn.user} onChange={change("user")} required />
          <input className={inputClass} aria-label="Password" placeholder="Password" type="password" autoComplete="new-password" value={conn.password} onChange={change("password")} />
          <select className={inputClass} aria-label="SSL mode" value={conn.sslmode} onChange={change("sslmode")}>
            <option value="require">Encrypted (require SSL)</option>
            <option value="verify-full">Encrypted and verified (verify-full)</option>
            <option value="disable">No encryption (not recommended)</option>
          </select>
          <div className="flex gap-2 md:col-span-2">
            <Button type="submit" loading={busy && !tables}>Connect</Button>
            <Button variant="ghost" onClick={() => { setOpen(false); setError(null); }}>Cancel</Button>
          </div>
        </form>

        {error && <Notice tone="error">{error}</Notice>}

        {tables && current && (
          <div className="space-y-3 pt-4 border-t border-line">
            <select className={inputClass} aria-label="Table" value={selected}
              onChange={(e) => { setSelected(Number(e.target.value)); setSkipped([]); }}>
              {tables.map((t, i) => (
                <option key={`${t.schema}.${t.table}`} value={i}>{t.schema}.{t.table} ({t.columns.length} columns)</option>
              ))}
            </select>
            <div className="flex flex-wrap gap-2 max-h-48 overflow-y-auto">
              {usable.map(c => (
                <label key={c.name} className="flex items-center gap-2 px-2.5 h-8 rounded border border-line text-xs font-mono cursor-pointer">
                  <input type="checkbox" className="accent-brand" checked={!skipped.includes(c.name)}
                    onChange={() => setSkipped(s => (s.includes(c.name) ? s.filter(x => x !== c.name) : [...s, c.name]))} />
                  {c.name} <span className="text-subtle">{c.type}</span>
                </label>
              ))}
            </div>
            <Button onClick={importTable} loading={busy} disabled={chosen.length === 0}>
              Import {chosen.length} column{chosen.length === 1 ? "" : "s"}
            </Button>
          </div>
        )}
      </div>
    </Panel>
  );
}
