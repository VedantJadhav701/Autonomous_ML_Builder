"use client";

import { apiFetch, errorMessage } from "@/lib/api";
import { parseCsvHead } from "@/lib/csv";
import DatabaseImport from "./DatabaseImport";
import DocumentReview, { type ExtractedDocument } from "./DocumentReview";

import { Upload } from "lucide-react";
import { Button, ButtonLink, Field, inputClass, Loading, Notice, PageHeader, Panel, tableClass, tdClass, thClass } from "@/components/ui";
import { useStudio } from "../StudioContext";
import { useState } from "react";


export default function CleanPage() {
  const { csvBytes, setCsvBytes, csvHeaders, setCsvHeaders, csvRows, setCsvRows, setTargetCol, setSuggestedTarget } = useStudio();
  const [loading, setLoading] = useState(false);

  const [importNote, setImportNote] = useState<string | null>(null);

  const [fileError, setFileError] = useState<string | null>(null);
  const [fileNotes, setFileNotes] = useState<string[]>([]);

  const [review, setReview] = useState<ExtractedDocument | null>(null);
  const [locked, setLocked] = useState<File | null>(null);  // a PDF waiting for its password
  const [password, setPassword] = useState("");

  // Every file goes to the engine first, which turns Excel, JSON, PDFs, photos or any CSV into one standard CSV.
  // `reviewed` skips the review step for a table the user has already checked.
  const processCSV = async (original: File, secret?: string, reviewed = false) => {
    setLoading(true);
    setFileError(null);
    setReview(null);
    setLocked(null);
    try {
      const upload = new FormData();
      upload.append("file", original);
      if (secret) upload.append("password", secret);
      const converted = await apiFetch(`/ingest`, { method: "POST", body: upload });
      const table = await converted.json().catch(() => null);
      if (converted.status === 422 && /\.pdf$/i.test(original.name)) setLocked(original);
      if (!converted.ok) throw new Error(errorMessage(table, converted.status, "Could not read the file"));
      if (table.needs_review && !reviewed) {
        const [columns, ...rows] = parseCsvHead(table.csv, Number.MAX_SAFE_INTEGER);
        setReview({ name: original.name.replace(/\.[^.]+$/, ""), columns, rows, notes: table.notes ?? [], flags: table.flags ?? [] });
        setPassword("");
        return;
      }

      const file = new File([table.csv], original.name.replace(/\.[^.]+$/, "") + ".csv", { type: "text/csv" });
      const records = parseCsvHead(table.csv, 6);
      const headers = records[0];
      const rows = records.slice(1).map(vals =>
        Object.fromEntries(headers.map((h, i) => [h, (vals[i] || "").trim()])));

      setFileNotes(table.notes ?? []);
      setCsvHeaders(headers);
      setCsvRows(rows);
      setCsvBytes(file);

      const form = new FormData();
      form.append("file", file);
      const res = await apiFetch(`/analyze-csv`, { method: "POST", body: form });
      const data = await res.json().catch(() => null);
      if (data?.suggested_target) {
        setSuggestedTarget(data.suggested_target);
        setTargetCol(data.suggested_target);
      } else {
        setTargetCol(headers[headers.length - 1]);
      }
    } catch (e) {
      setFileError(e instanceof Error ? e.message : "Could not read the file.");
    } finally {
      setLoading(false);
    }
  };

  const handleFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    setImportNote(null);
    if (f) processCSV(f);
    e.target.value = "";  // so the same file can be chosen again
  };

  const loadSample = (type: 'churn' | 'pricing') => {
    const csvData = type === 'churn' 
      ? `age,salary,contract_length,monthly_charges,total_charges,churn
32,54000,12,65,780,No
45,82000,24,95,2280,Yes
22,31000,6,45,270,No
38,61000,12,70,840,Yes
29,48000,12,55,660,No
52,91000,24,105,2520,No
31,52000,1,60,60,Yes
41,75000,12,85,1020,No
25,35000,6,50,300,No
47,88000,24,90,2160,No
35,62000,12,75,900,Yes
28,44000,6,55,330,No
50,95000,24,110,2640,No
33,56000,1,65,65,Yes
42,78000,12,80,960,No
26,38000,6,48,288,No
48,89000,24,95,2280,No
36,64000,12,72,864,Yes
24,32000,6,42,252,No
49,92000,24,100,2400,No`
      : `strike_price,spot_price,volatility,time_to_expiry,interest_rate,option_price
100,105,0.2,0.5,0.05,7.45
90,92,0.25,1.0,0.03,8.20
110,108,0.15,0.25,0.04,2.15
95,95,0.3,0.5,0.02,6.75
105,110,0.22,0.75,0.045,9.12
85,80,0.28,0.2,0.025,1.35
120,115,0.18,1.2,0.06,5.80
100,98,0.25,0.5,0.04,4.25
115,112,0.2,0.8,0.05,6.40
95,100,0.3,0.3,0.03,8.90
100,102,0.2,0.5,0.05,5.10
90,88,0.25,1.0,0.03,4.50
110,112,0.15,0.25,0.04,4.75
95,92,0.3,0.5,0.02,3.10
105,100,0.22,0.75,0.045,4.20
85,88,0.28,0.2,0.025,5.85
120,125,0.18,1.2,0.06,12.40
100,100,0.25,0.5,0.04,5.95
115,118,0.2,0.8,0.05,10.20
95,98,0.3,0.3,0.03,7.15`;
    
    const blob = new Blob([csvData], { type: 'text/csv' });
    const file = new File([blob], `${type}_sample.csv`, { type: 'text/csv' });
    setImportNote(null);
    processCSV(file);
  };

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    const f = e.dataTransfer.files?.[0];
    if (f) { setImportNote(null); processCSV(f); }
  };

  return (
    <>
      <PageHeader title="Data" description="Add past cases, one row each, with a column that says how each one turned out."
        actions={csvBytes && <ButtonLink href="/studio/train">Continue to training</ButtonLink>} />

      {fileError && <Notice tone="error">{fileError}</Notice>}

      {locked && (
        <form className="flex flex-wrap items-end gap-2" onSubmit={e => { e.preventDefault(); processCSV(locked, password); }}>
          <Field label="PDF password" htmlFor="pdf-password" hint="Used once to open the file. It is not saved.">
            <input id="pdf-password" type="password" autoComplete="off" value={password} className={inputClass}
              onChange={e => setPassword(e.target.value)} />
          </Field>
          <Button type="submit" disabled={!password}>Open PDF</Button>
        </form>
      )}

      {csvBytes ? (
        <>
          <Notice tone="ok">
            <span className="font-semibold">{csvBytes.name} Loaded</span>
            {importNote && <span className="block text-muted">{importNote}</span>}
            {fileNotes.map((n, i) => <span key={i} className="block text-muted">{n}</span>)}
          </Notice>
          <Panel title="Preview" description={`${csvHeaders.length} columns, first ${csvRows.length} rows`} flush
            actions={<Button variant="secondary" size="sm" onClick={() => setCsvBytes(null)}>Replace data</Button>}>
            <div className="overflow-x-auto">
              <table className={tableClass}>
                <thead><tr>{csvHeaders.map((h, i) => <th key={i} className={thClass}>{h}</th>)}</tr></thead>
                <tbody>
                  {csvRows.map((row, i) => (
                    <tr key={i}>
                      {csvHeaders.map((h, j) => <td key={j} className={`${tdClass} whitespace-nowrap max-w-64 truncate`}>{row[h]}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        </>
      ) : loading ? (
        <Loading label="Reading your file… a scan can take a minute." />
      ) : review ? (
        <DocumentReview doc={review} onCancel={() => setReview(null)} onUse={file => processCSV(file, undefined, true)} />
      ) : (
        <>
          <label onDragOver={(e) => e.preventDefault()} onDrop={onDrop}
            className="flex flex-col items-center text-center px-6 py-14 rounded-lg border border-dashed border-line-strong bg-surface cursor-pointer hover:border-brand focus-within:border-brand">
            <Upload className="w-7 h-7 text-brand mb-3" aria-hidden />
            <span className="text-base font-semibold">Drop a spreadsheet, PDF or photo of a table here, or choose one</span>
            <span className="text-sm text-muted mt-1">CSV, Excel or JSON up to 5 MB; PDF or photo up to 10 MB. You check anything read from a document.</span>
            <input type="file" accept=".csv,.tsv,.txt,.xlsx,.xlsm,.xls,.json,.jsonl,.ndjson,.pdf,.png,.jpg,.jpeg,.webp,.bmp,.tif,.tiff" onChange={handleFile} className="sr-only" />
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm text-muted mr-1">No file handy? Try example data:</span>
            <Button variant="ghost" size="sm" onClick={() => loadSample("churn")}>Customer churn</Button>
            <Button variant="ghost" size="sm" onClick={() => loadSample("pricing")}>Option pricing</Button>
          </div>
        </>
      )}

      {!csvBytes && !review && <DatabaseImport onImport={(file, note) => { setImportNote(note); processCSV(file); }} />}
    </>
  );
}
