"use client";

/* eslint-disable @typescript-eslint/no-explicit-any */
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis } from "recharts";
import { algorithmName, Panel, Stat } from "@/components/ui";

const AXIS = { fill: "#52616d", fontSize: 11 };
const TOOLTIP = { background: "#fff", border: "1px solid #c3ccd3", borderRadius: 6, fontSize: 12, color: "#0f1c26" };

function ConfusionMatrix({ labels, matrix }: { labels: string[]; matrix: number[][] }) {
  const max = Math.max(1, ...matrix.flat());
  return (
    <div className="overflow-x-auto">
      <table className="w-full table-fixed text-sm text-center border-separate border-spacing-1">
        <caption className="sr-only">Confusion matrix: rows are what really happened, columns what the model predicted</caption>
        <thead>
          <tr>
            <th className="w-32 text-xs font-semibold text-muted text-left">Actual \ Predicted</th>
            {labels.map(l => <th key={l} className="text-xs font-semibold text-muted">{l}</th>)}
          </tr>
        </thead>
        <tbody>
          {matrix.map((row, r) => (
            <tr key={labels[r]}>
              <th className="text-xs font-semibold text-muted text-left">{labels[r]}</th>
              {row.map((v, c) => {
                const share = v / max; // one hue, light to dark: magnitude
                return (
                  <td key={c} className={`h-16 rounded font-semibold ${r === c ? "ring-1 ring-brand" : ""}`}
                    style={{ background: `color-mix(in srgb, var(--color-brand) ${Math.round(share * 90) + 5}%, white)`,
                             color: share > 0.5 ? "#fff" : "#0f1c26" }}>
                    {v}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="text-xs text-muted mt-2">Outlined cells are correct predictions.</p>
    </div>
  );
}

function ActualVsPredicted({ data }: { data: any[] }) {
  return (
    <div className="h-72">
      <ResponsiveContainer>
        <ScatterChart margin={{ top: 8, right: 8, bottom: 20, left: 8 }}>
          <CartesianGrid stroke="#e8ecef" />
          <XAxis type="number" dataKey="actual" name="Actual" tick={AXIS} stroke="#c3ccd3"
            label={{ value: "Actual", position: "insideBottom", offset: -12, ...AXIS }} />
          <YAxis type="number" dataKey="predicted" name="Predicted" tick={AXIS} stroke="#c3ccd3"
            label={{ value: "Predicted", angle: -90, position: "insideLeft", ...AXIS }} />
          <Tooltip contentStyle={TOOLTIP} />
          <Scatter data={data} fill="#0b5c63" fillOpacity={0.55} />
        </ScatterChart>
      </ResponsiveContainer>
    </div>
  );
}

export function ModelScores({ results }: { results: any }) {
  const f1 = results.metrics?.F1_Score, r2 = results.metrics?.R2_Score;
  const isClass = typeof f1 === "number";
  const score = isClass ? f1 : r2;
  return (
    <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
      <Stat highlight label={isClass ? "F1 score on unseen data" : "R² on unseen data"}
        value={typeof score === "number" ? score.toFixed(3) : "–"}
        sub={isClass ? "1.0 is perfect. Balances catches against false alarms." : "1.0 is perfect. Share of variation explained."} />
      <Stat label="Rows used" value={results.n_samples?.toLocaleString() ?? "–"} />
      <Stat label="Columns used" value={results.n_features ?? "–"} />
      <Stat label="Algorithm" value={<span className="text-lg">{algorithmName(results.model_name)}</span>}
        sub={results.training_time_sec ? `Trained in ${results.training_time_sec}s` : undefined} />
    </div>
  );
}

export function ModelCharts({ results }: { results: any }) {
  const importance = Object.entries(results.feature_importance ?? {})
    .map(([k, v]) => ({ name: k.split("__").pop() ?? k, val: v as number }))
    .sort((a, b) => b.val - a.val)
    .slice(0, 8);
  const plots = results.plots;
  return (
    <div className="grid lg:grid-cols-2 gap-6 items-start">
      <Panel title={plots?.type === "confusion_matrix" ? "Right and wrong predictions" : "Predicted against actual"}
        description="Measured on rows the model did not train on.">
        {plots?.type === "confusion_matrix" ? <ConfusionMatrix labels={plots.labels.map(String)} matrix={plots.matrix} />
          : plots?.data ? <ActualVsPredicted data={plots.data} />
          : <p className="text-sm text-muted">No chart is available for this model.</p>}
      </Panel>

      <Panel title="What drives the predictions" description="Average influence of each input (SHAP).">
        {importance.length > 0 ? (
          <div style={{ height: importance.length * 34 + 12 }}>
            <ResponsiveContainer>
              <BarChart data={importance} layout="vertical" margin={{ left: 8, right: 8 }}>
                <XAxis type="number" hide />
                <YAxis dataKey="name" type="category" width={200} tick={AXIS} axisLine={false} tickLine={false}
                  tickFormatter={(v: string) => (v.length > 30 ? `${v.slice(0, 29)}…` : v)} />
                <Tooltip cursor={{ fill: "#f4f6f7" }} contentStyle={TOOLTIP} formatter={(v) => [Number(v).toFixed(3), "Influence"]} />
                <Bar dataKey="val" fill="#0b5c63" radius={[0, 4, 4, 0]} barSize={16} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        ) : <p className="text-sm text-muted">Input influence isn&apos;t available for this model.</p>}
      </Panel>
    </div>
  );
}
