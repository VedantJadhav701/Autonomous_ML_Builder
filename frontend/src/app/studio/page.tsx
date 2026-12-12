"use client";

import Link from "next/link";
import { Boxes } from "lucide-react";
import { useStudio } from "./StudioContext";
import { Badge, ButtonLink, EmptyState, Notice, PageHeader, Panel, tableClass, tdClass, thClass } from "@/components/ui";

const STEPS = [
  { title: "Add data", text: "Upload past cases with their outcomes, or import a table from PostgreSQL.", href: "/studio/clean" },
  { title: "Check and train", text: "Leaks and data problems are flagged before a model is built.", href: "/studio/train" },
  { title: "Set the cut-off", text: "Price mistakes in money and choose where to draw the line.", href: "/studio/decisions" },
];

export default function Overview() {
  const { models, jobStatus } = useStudio();
  const running = jobStatus?.status === "running" || jobStatus?.status === "queued";

  return (
    <>
      <PageHeader title="Overview" description="Your models and what each one is for."
        actions={<ButtonLink href="/studio/clean">New model</ButtonLink>} />

      {running && (
        <Notice tone="info">
          Training in progress: {jobStatus.stage} ({jobStatus.progress}%).{" "}
          <Link href="/studio/train" className="font-semibold text-brand underline">View progress</Link>
        </Notice>
      )}

      {models.length === 0 ? (
        <EmptyState icon={<Boxes className="w-7 h-7" />} title="No models yet"
          action={<ButtonLink href="/studio/clean">Add your data</ButtonLink>}>
          Upload a file of past cases that says how each one turned out, such as loans and whether they defaulted.
        </EmptyState>
      ) : (
        <Panel title="Models" flush actions={<ButtonLink href="/studio/models" variant="secondary" size="sm">Manage</ButtonLink>}>
          <div className="overflow-x-auto">
            <table className={tableClass}>
              <thead>
                <tr>
                  <th className={thClass}>Model</th><th className={thClass}>Predicts</th><th className={thClass}>Type</th>
                  <th className={thClass}>Live version</th><th className={`${thClass} text-right`}>Test score</th>
                  <th className={thClass}>Updated</th>
                </tr>
              </thead>
              <tbody>
                {models.map(m => {
                  const f1 = m.metrics?.F1_Score, r2 = m.metrics?.R2_Score;
                  return (
                    <tr key={m.id}>
                      <td className={`${tdClass} font-semibold`}>{m.name}</td>
                      <td className={tdClass}>{m.target_col}</td>
                      <td className={tdClass}><Badge>{m.task_type}</Badge></td>
                      <td className={tdClass}>{m.active_version_no ? <Badge tone="good">v{m.active_version_no} live</Badge> : <Badge tone="warn">none</Badge>}</td>
                      <td className={`${tdClass} text-right`}>
                        {typeof f1 === "number" ? `F1 ${f1.toFixed(3)}` : typeof r2 === "number" ? `R² ${r2.toFixed(3)}` : "–"}
                      </td>
                      <td className={`${tdClass} text-muted whitespace-nowrap`}>{new Date(m.updated_at * 1000).toLocaleDateString()}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Panel>
      )}

      <Panel title="How a model gets to production" flush>
        <ol className="grid md:grid-cols-3 md:divide-x divide-line max-md:divide-y">
          {STEPS.map((s, i) => (
            <li key={s.title} className="p-5">
              <Link href={s.href} className="text-sm font-semibold text-brand hover:underline">{i + 1}. {s.title}</Link>
              <p className="text-[13px] text-muted mt-1">{s.text}</p>
            </li>
          ))}
        </ol>
      </Panel>
    </>
  );
}
