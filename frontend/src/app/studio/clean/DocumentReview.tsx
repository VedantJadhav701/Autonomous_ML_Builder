"use client";

import { useState } from "react";
import { Download } from "lucide-react";
import { toCsv } from "@/lib/csv";
import { Button, Notice, Panel, tableClass, thClass } from "@/components/ui";

export interface Flag { row: number; column: string; reason: string }
export interface ExtractedDocument {
  name: string;          // file name without extension
  columns: string[];
  rows: string[][];
  notes: string[];
  flags: Flag[];
}

const SHOWN = 300;

/** A table read from a PDF or photo can contain mistakes, so a person checks it before it is used. */
export default function DocumentReview({ doc, onUse, onCancel }:
  { doc: ExtractedDocument; onUse: (file: File) => void; onCancel: () => void }) {
  const [rows, setRows] = useState(doc.rows);
  const [checked, setChecked] = useState(false);

  const reasons = new Map<string, string>();
  doc.flags.forEach(f => {
    const key = `${f.row}|${f.column}`;
    reasons.set(key, reasons.has(key) ? `${reasons.get(key)}; ${f.reason}` : f.reason);
  });
  const flaggedRows = new Set(doc.flags.map(f => f.row));
  // Long documents show the first rows plus every row that needs a look.
  const visible = rows.map((_, i) => i).filter(i => i < SHOWN || flaggedRows.has(i));

  const asFile = () => new File([toCsv([doc.columns, ...rows])], `${doc.name}.csv`, { type: "text/csv" });
  const download = () => {
    const url = URL.createObjectURL(asFile());
    const a = document.createElement("a");
    a.href = url;
    a.download = `${doc.name}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };
  const edit = (r: number, c: number, value: string) =>
    setRows(old => old.map((row, i) => i === r ? row.map((v, j) => j === c ? value : v) : row));

  return (
    <Panel title="Check what we read" description={`${rows.length} rows, ${doc.columns.length} columns from your document`}
      actions={<Button variant="secondary" size="sm" onClick={onCancel}>Discard</Button>}>
      <div className="space-y-4">
        <Notice tone={doc.flags.length ? "warn" : "info"}>
          {doc.flags.length
            ? <span className="font-semibold block">{reasons.size} highlighted {reasons.size === 1 ? "value needs" : "values need"} checking against your document.</span>
            : <span className="font-semibold block">Nothing looked doubtful, but please compare a few rows with your document.</span>}
          {doc.notes.map((n, i) => <span key={i} className="block text-muted">{n}</span>)}
        </Notice>

        <div className="overflow-auto max-h-[28rem] border border-line rounded-md">
          <table className={tableClass}>
            <thead><tr>{doc.columns.map(h => <th key={h} className={thClass}>{h}</th>)}</tr></thead>
            <tbody>
              {visible.map(r => (
                <tr key={r}>
                  {rows[r].map((value, c) => {
                    const reason = reasons.get(`${r}|${doc.columns[c]}`);
                    return (
                      <td key={c} className="p-0.5 border-b border-line">
                        <input value={value} onChange={e => edit(r, c, e.target.value)} title={reason}
                          aria-label={`${doc.columns[c]}, row ${r + 1}${reason ? `, ${reason}` : ""}`}
                          className={`w-full min-w-28 h-8 px-2 rounded border text-[13px] bg-transparent focus:outline-2 focus:outline-brand ${reason ? "border-warn bg-warn-tint" : "border-transparent"}`} />
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {visible.length < rows.length && (
          <p className="text-xs text-muted">Showing {visible.length} of {rows.length} rows. Download the CSV to see them all.</p>
        )}

        <label className="flex items-start gap-2 text-[13px]">
          <input type="checkbox" checked={checked} onChange={e => setChecked(e.target.checked)} className="mt-0.5" />
          I have checked these values against the document.
        </label>
        <div className="flex flex-wrap gap-2">
          <Button disabled={!checked} onClick={() => onUse(asFile())}>Use this table</Button>
          <Button variant="secondary" onClick={download}><Download className="w-4 h-4" aria-hidden />Download CSV</Button>
        </div>
        <p className="text-xs text-muted">
          Training needs many past cases, each with how it turned out. A single statement is useful as a clean
          spreadsheet, but it is not enough to train a model on.
        </p>
      </div>
    </Panel>
  );
}
