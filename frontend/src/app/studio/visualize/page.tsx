"use client";

/* eslint-disable @typescript-eslint/no-explicit-any */
import { useState } from "react";
import { BarChart3, Check, Download, Link2 } from "lucide-react";
import { useStudio } from "../StudioContext";
import { apiFetch, downloadFile, errorMessage } from "@/lib/api";
import { algorithmName, Badge, Button, ButtonLink, EmptyState, Notice, PageHeader, Panel } from "@/components/ui";
import { ModelCharts, ModelScores } from "@/components/model-report";
import { ChangeReport } from "@/components/change-report";

export default function ResultsPage() {
  const { results, jobId } = useStudio();
  const [copied, setCopied] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const share = async () => {
    if (!jobId) return;
    setActionError(null);
    try {
      // The link carries an unguessable token, not the job id, so only people you share it with can open it.
      const res = await apiFetch(`/jobs/${jobId}/share`, { method: "POST" });
      const body = await res.json().catch(() => null);
      if (!res.ok) throw new Error(errorMessage(body, res.status, "Could not create the link"));
      const baseUrl = window.location.hostname === "localhost" ? "https://autostack-ai.vercel.app" : window.location.origin;
      await navigator.clipboard.writeText(`${baseUrl}/report/${body.token}`);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Could not create the link.");
    }
  };

  const download = async (path: string, filename: string) => {
    setActionError(null);
    try {
      await downloadFile(path, filename);
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Download failed.");
    }
  };

  if (!results) {
    return (
      <>
        <PageHeader title="Results" description="How well the latest model does, and why." />
        <EmptyState icon={<BarChart3 className="w-7 h-7" />} title="No results yet"
          action={<ButtonLink href="/studio/train">Train a model</ButtonLink>}>
          Scores and charts appear here after a training run.
        </EmptyState>
      </>
    );
  }

  const health = results.data_health;
  const issues: any[] = (health?.findings ?? []).filter((f: any) => f.severity !== "info");

  return (
    <>
      <PageHeader title="Results" description={`Latest run: ${algorithmName(results.model_name)}, predicting ${results.target_col ?? "the target"}.`}
        actions={<>
          <Button variant="secondary" onClick={share}>
            {copied ? <Check className="w-4 h-4" aria-hidden /> : <Link2 className="w-4 h-4" aria-hidden />}
            {copied ? "Link copied" : "Copy public link"}
          </Button>
          <ButtonLink href="/studio/decisions">Set the cut-off</ButtonLink>
        </>} />

      {actionError && <Notice tone="error">{actionError}</Notice>}

      <ModelScores results={results} />

      {health && (
        <Panel title="Data health at training time">
          <div className="space-y-2">
            {issues.length === 0 && <Notice tone="ok">No leaks or data problems were flagged.</Notice>}
            {issues.map((f, i) => (
              <Notice key={i} tone={f.severity === "critical" ? "error" : "warn"}>
                <p className="font-semibold">{f.title}</p>
                <p className="text-muted">{f.detail}</p>
              </Notice>
            ))}
            {results.excluded_columns?.length > 0 && (
              <p className="text-[13px] text-muted flex flex-wrap items-center gap-1.5">
                Left out of training: {results.excluded_columns.map((c: string) => <Badge key={c}>{c}</Badge>)}
              </p>
            )}
          </div>
        </Panel>
      )}

      <ModelCharts results={results} />

      {results.suggestions?.length > 0 && (
        <Panel title="Ways to improve">
          <ul className="list-disc pl-4 space-y-1.5 text-sm text-muted">
            {results.suggestions.map((s: string, i: number) => <li key={i}>{s}</li>)}
          </ul>
        </Panel>
      )}

      {(results.cleaning?.length > 0 || results.file_notes?.length > 0) && (
        <Panel title="What we changed in your data" description="The cleaned data download below includes these changes.">
          <ChangeReport changes={results.cleaning} notes={results.file_notes} />
        </Panel>
      )}

      <Panel title="Export" description="The trained pipeline (scikit-learn, .joblib) and the cleaned data it was built from.">
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" onClick={() => download(`/download-model/${jobId}`, `autostack_${results.model_name}.joblib`)}>
            <Download className="w-4 h-4" aria-hidden /> Download model
          </Button>
          <Button variant="secondary" onClick={() => download(`/download-clean-data/${jobId}`, "autostack_cleaned_data.csv")}>
            <Download className="w-4 h-4" aria-hidden /> Download cleaned data
          </Button>
        </div>
      </Panel>
    </>
  );
}
