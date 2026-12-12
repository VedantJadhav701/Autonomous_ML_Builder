"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, Info, Loader2, ShieldAlert, Undo2 } from "lucide-react";
import { apiFetch, errorMessage } from "@/lib/api";
import { useStudio } from "../StudioContext";
import { Button, Notice } from "@/components/ui";
import { ChangeReport, type Change } from "@/components/change-report";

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
  cleaning?: Change[];
}

const STYLE = {
  critical: { box: "border-bad/30 bg-bad-tint", text: "text-bad", Icon: ShieldAlert },
  warning: { box: "border-warn/30 bg-warn-tint", text: "text-warn", Icon: AlertTriangle },
  info: { box: "border-line bg-canvas", text: "text-muted", Icon: Info },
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
    <div className="space-y-2.5" aria-live="polite">
      <div className="flex items-center justify-between">
        <h3 className="text-[13px] font-semibold">Data health</h3>
        {loading && <span className="flex items-center gap-1.5 text-xs text-muted"><Loader2 className="w-3 h-3 animate-spin" />Checking…</span>}
      </div>

      {err && <Notice tone="warn">Couldn&apos;t check this file ({err}). You can still train.</Notice>}

      {report && !!report.cleaning?.length && (
        <details className="p-3.5 rounded-md border border-line bg-surface" open={report.cleaning.some(c => c.change.includes("ASSUMED"))}>
          <summary className="text-[13px] font-semibold cursor-pointer">What we will change before training ({report.cleaning.length})</summary>
          <div className="mt-2.5"><ChangeReport changes={report.cleaning} /></div>
        </details>
      )}

      {report && report.status === "ok" && report.findings.length === 0 && (
        <Notice tone="ok">No problems found in {report.usable_rows.toLocaleString()} usable rows.</Notice>
      )}

      {report?.findings.map((f, i) => {
        const s = STYLE[f.severity];
        const cols = f.exclude_columns.filter(c => !excludedCols.includes(c));
        return (
          <div key={`${f.id}-${f.column}-${i}`} className={`p-3.5 rounded-md border ${s.box}`}>
            <div className="flex items-start gap-3">
              <s.Icon className={`w-4 h-4 mt-0.5 shrink-0 ${s.text}`} aria-hidden />
              <div className="min-w-0">
                <p className={`text-[13px] font-semibold ${s.text}`}>{f.title}</p>
                <p className="text-[13px] text-muted mt-0.5">{f.detail}</p>
                {cols.length > 0 && (
                  <Button variant="secondary" size="sm" className="mt-2" onClick={() => exclude(cols)}>
                    Exclude {cols.length === 1 ? `“${cols[0]}”` : `${cols.length} columns`} from training
                  </Button>
                )}
              </div>
            </div>
          </div>
        );
      })}

      {suggestions.length > 1 && (
        <Button size="sm" onClick={() => exclude(suggestions)}>Exclude all {suggestions.length} suggested columns</Button>
      )}

      {excludedCols.length > 0 && (
        <div className="p-3 rounded-md border border-line bg-canvas space-y-2">
          <p className="text-[13px] font-semibold">Left out of training:</p>
          <div className="flex flex-wrap gap-2">
            {excludedCols.map(c => (
              <button key={c} type="button" onClick={() => restore(c)} title="Put it back"
                className="inline-flex items-center gap-1.5 px-2 h-7 rounded border border-line-strong bg-surface font-mono text-xs cursor-pointer hover:border-brand">
                {c}<Undo2 className="w-3 h-3 text-muted" />
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
