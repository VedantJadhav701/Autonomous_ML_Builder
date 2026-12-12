"use client";

import { useState } from "react";
import { Database, Loader2 } from "lucide-react";
import { apiFetch, errorMessage } from "@/lib/api";

interface TableInfo {
  schema: string;
  table: string;
  columns: { name: string; type: string }[];
}

const input =
  "w-full h-11 px-4 bg-white/[0.03] border border-white/10 rounded-xl text-sm font-medium outline-none focus:ring-2 focus:ring-blue-500";
const button =
  "h-11 px-6 rounded-xl text-sm font-bold bg-blue-600 hover:bg-blue-500 disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2";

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
      <button onClick={() => setOpen(true)}
        className="self-start flex items-center gap-2 px-5 h-11 rounded-xl bg-white/5 border border-white/10 text-sm font-bold hover:bg-white/10">
        <Database className="w-4 h-4" /> Import from a PostgreSQL database
      </button>
    );
  }

  return (
    <div className="p-8 rounded-3xl border border-white/10 bg-white/[0.02] space-y-5">
      <div className="space-y-1">
        <h3 className="font-bold italic text-lg">Import from PostgreSQL</h3>
        <p className="text-xs text-zinc-500">
          Use a read-only database user. Your password is used for this request only and is never stored. The database
          must be reachable from the internet.
        </p>
      </div>

      <form onSubmit={connect} className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <input className={input} aria-label="Host" placeholder="Host (db.example.com)" value={conn.host} onChange={change("host")} required />
        <input className={input} aria-label="Port" placeholder="Port" inputMode="numeric" value={conn.port} onChange={change("port")} />
        <input className={input} aria-label="Database" placeholder="Database" value={conn.database} onChange={change("database")} required />
        <input className={input} aria-label="User" placeholder="User" autoComplete="off" value={conn.user} onChange={change("user")} required />
        <input className={input} aria-label="Password" placeholder="Password" type="password" autoComplete="new-password" value={conn.password} onChange={change("password")} />
        <select className={input} aria-label="SSL mode" value={conn.sslmode} onChange={change("sslmode")}>
          <option value="require" className="bg-zinc-900">Encrypted (require SSL)</option>
          <option value="verify-full" className="bg-zinc-900">Encrypted and verified (verify-full)</option>
          <option value="disable" className="bg-zinc-900">No encryption (not recommended)</option>
        </select>
        <button type="submit" disabled={busy} className={button}>
          {busy && !tables && <Loader2 className="w-4 h-4 animate-spin" />} Connect
        </button>
        <button type="button" onClick={() => { setOpen(false); setError(null); }}
          className="h-11 px-6 rounded-xl text-sm font-bold bg-white/5 hover:bg-white/10">
          Cancel
        </button>
      </form>

      {error && <div role="alert" className="p-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-xs font-bold">{error}</div>}

      {tables && current && (
        <div className="space-y-4 pt-2 border-t border-white/5">
          <select className={input} aria-label="Table" value={selected}
            onChange={(e) => { setSelected(Number(e.target.value)); setSkipped([]); }}>
            {tables.map((t, i) => (
              <option key={`${t.schema}.${t.table}`} value={i} className="bg-zinc-900">
                {t.schema}.{t.table} ({t.columns.length} columns)
              </option>
            ))}
          </select>
          <div className="flex flex-wrap gap-2 max-h-48 overflow-y-auto">
            {usable.map(c => (
              <label key={c.name} className="flex items-center gap-2 px-3 h-8 rounded-lg bg-white/5 text-xs font-mono cursor-pointer">
                <input type="checkbox" checked={!skipped.includes(c.name)}
                  onChange={() => setSkipped(s => (s.includes(c.name) ? s.filter(x => x !== c.name) : [...s, c.name]))} />
                {c.name} <span className="text-zinc-600">{c.type}</span>
              </label>
            ))}
          </div>
          <button onClick={importTable} disabled={busy || chosen.length === 0} className={button}>
            {busy && <Loader2 className="w-4 h-4 animate-spin" />} Import {chosen.length} column{chosen.length === 1 ? "" : "s"}
          </button>
        </div>
      )}
    </div>
  );
}
