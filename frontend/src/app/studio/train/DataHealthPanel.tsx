"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Info, Loader2, ShieldAlert, Undo2 } from "lucide-react";
import { apiFetch, errorMessage } from "@/lib/api";
import { useStudio } from "../StudioContext";

interface Finding {
  id: string;
  severity: "critical" | "warning" | "info";
  title: string;
  detail: string;
  column: string | null;
  exclude_columns: string[];
}
interface Report {
  status: "ok" | "warnings" | "critical";
  usable_rows: number;
  findings: Finding[];
  suggested_exclusions: string[];
}

const STYLE = {
  critical: { box: "border-red-500/30 bg-red-500/5", text: "text-red-400", Icon: ShieldAlert },
  warning: { box: "border-amber-500/30 bg-amber-500/5", text: "text-amber-400", Icon: AlertTriangle },
  info: { box: "border-white/10 bg-white/[0.02]", text: "text-zinc-400", Icon: Info },
} as const;

export default function DataHealthPanel() {
  const { csvBytes, targetCol, excludedCols, setExcludedCols } = useStudio();
  // The answer is stored with the question it answers; anything else on screen is "still checking".
  const [answer, setAnswer] = useState<{ key: string; report: Report | null; err: string | null } | null>(null);
  const excludedKey = excludedCols.join("\u0000");
  const key = csvBytes ? `${csvBytes.name}|${csvBytes.size}|${csvBytes.lastModified}|${targetCol}|${excludedKey}` : "";
  const current = answer && answer.key === key ? answer : null;
  const loading = !!key && current === null;
  const report = current?.report ?? null;
  const err = current?.err ?? null;

  useEffect(() => {
    if (!csvBytes || !targetCol) return;
    const ctrl = new AbortController();
    const form = new FormData();
    form.append("file", csvBytes);
    form.append("target_column", targetCol);
    form.append("exclude_columns", JSON.stringify(excludedCols));
    apiFetch("/data-health", { method: "POST", body: form, signal: ctrl.signal })
      .then(async (res) => {
        const body = await res.json().catch(() => null);
        if (!res.ok) throw new Error(errorMessage(body, res.status, "Could not check the data"));
        setAnswer({ key, report: body as Report, err: null });
      })
      .catch((e: unknown) => {
        if (ctrl.signal.aborted) return;  // superseded by a newer request
        setAnswer({ key, report: null, err: e instanceof Error ? e.message : "Could not check the data." });
      });
    return () => ctrl.abort();
    // `key` already encodes the file, target and exclusions, so it is the only trigger needed
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  if (!csvBytes || !targetCol) return null;

  const exclude = (cols: string[]) => setExcludedCols(Array.from(new Set([...excludedCols, ...cols])));
  const restore = (col: string) => setExcludedCols(excludedCols.filter(c => c !== col));
  const suggestions = (report?.suggested_exclusions ?? []).filter(c => !excludedCols.includes(c));

  return (
    <div className="space-y-3" aria-live="polite">
      <div className="flex items-center justify-between">
        <label className="text-[10px] font-black uppercase tracking-widest text-zinc-500">Data health</label>
        {loading && <span className="flex items-center gap-2 text-[10px] text-zinc-500"><Loader2 className="w-3 h-3 animate-spin" />Checking…</span>}
      </div>

      {err && <div className="p-3 rounded-xl border border-white/10 text-xs text-zinc-400">Couldn&apos;t check this file ({err}). You can still train.</div>}

      {report && report.status === "ok" && (
        <div className="p-4 rounded-2xl border border-emerald-500/20 bg-emerald-500/5 flex items-center gap-3 text-sm">
          <CheckCircle2 className="w-5 h-5 text-emerald-500" />
          <span className="font-bold">No problems found in {report.usable_rows.toLocaleString()} usable rows.</span>
        </div>
      )}

      {report?.findings.map((f, i) => {
        const s = STYLE[f.severity];
        const cols = f.exclude_columns.filter(c => !excludedCols.includes(c));
        return (
          <div key={`${f.id}-${f.column}-${i}`} className={`p-4 rounded-2xl border ${s.box} space-y-2`}>
            <div className="flex items-start gap-3">
              <s.Icon className={`w-4 h-4 mt-0.5 shrink-0 ${s.text}`} />
              <div className="space-y-1 min-w-0">
                <p className={`text-sm font-black ${s.text}`}>{f.title}</p>
                <p className="text-xs text-zinc-400 leading-relaxed">{f.detail}</p>
              </div>
            </div>
            {cols.length > 0 && (
              <button
                onClick={() => exclude(cols)}
                className="ml-7 px-3 h-8 rounded-lg bg-white/10 hover:bg-white/20 text-[11px] font-bold transition-colors"
              >
                Exclude {cols.length === 1 ? `“${cols[0]}”` : `${cols.length} columns`} from training
              </button>
            )}
          </div>
        );
      })}

      {suggestions.length > 1 && (
        <button onClick={() => exclude(suggestions)} className="px-4 h-9 rounded-xl bg-blue-600 hover:bg-blue-500 text-xs font-bold">
          Exclude all {suggestions.length} suggested columns
        </button>
      )}

      {excludedCols.length > 0 && (
        <div className="p-3 rounded-xl border border-white/10 bg-white/[0.02] text-xs space-y-2">
          <p className="font-bold text-zinc-300">Left out of training:</p>
          <div className="flex flex-wrap gap-2">
            {excludedCols.map(c => (
              <button key={c} onClick={() => restore(c)} title="Put it back"
                className="flex items-center gap-1.5 px-2.5 h-7 rounded-lg bg-white/10 hover:bg-white/20 font-mono">
                {c}<Undo2 className="w-3 h-3 opacity-60" />
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
