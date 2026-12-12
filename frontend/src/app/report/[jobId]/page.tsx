"use client";

/* eslint-disable @typescript-eslint/no-explicit-any */
import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { API_BASE } from "@/lib/api";
import { EmptyState, Loading, Logo, PageHeader } from "@/components/ui";
import { ModelCharts, ModelScores } from "@/components/model-report";

export default function PublicReportPage() {
  const { jobId: token } = useParams(); // the URL segment is an unguessable share token
  const [results, setResults] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!token) return;
    const ctrl = new AbortController();
    fetch(`${API_BASE}/public/report/${encodeURIComponent(String(token))}`, { signal: ctrl.signal })
      .then(async res => {
        if (!res.ok) throw new Error("This report link is invalid or was revoked.");
        setResults(await res.json());
      })
      .catch(e => { if (!ctrl.signal.aborted) setError(e instanceof Error ? e.message : "Could not load the report."); });
    return () => ctrl.abort();
  }, [token]);

  return (
    <div className="max-w-6xl mx-auto px-4 sm:px-8 py-6 space-y-6">
      <Link href="/" aria-label="AutoStack home"><Logo /></Link>
      {error ? <EmptyState title="Report unavailable">{error}</EmptyState>
        : !results ? <Loading label="Loading report…" />
        : (
          <>
            <PageHeader title="Shared model report"
              description={`${results.model_name ?? "Model"}${results.target_col ? `, predicting ${results.target_col}` : ""}. Scores are measured on data held back from training.`} />
            <ModelScores results={results} />
            <ModelCharts results={results} />
          </>
        )}
    </div>
  );
}
