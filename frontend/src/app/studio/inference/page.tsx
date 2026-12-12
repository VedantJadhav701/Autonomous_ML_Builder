"use client";

/* eslint-disable @typescript-eslint/no-explicit-any */
import { useEffect, useState } from "react";
import { Zap } from "lucide-react";
import { useStudio } from "../StudioContext";
import { apiFetch, errorMessage } from "@/lib/api";
import { algorithmName, Button, ButtonLink, EmptyState, Field, inputClass, Loading, Notice, PageHeader, Panel } from "@/components/ui";

export default function PredictPage() {
  const { selectedModelId } = useStudio();
  const modelQuery = selectedModelId ? `?model_id=${encodeURIComponent(selectedModelId)}` : "";

  // Metadata is stored with the model it belongs to, so switching models never shows the old form.
  const [loaded, setLoaded] = useState<{ query: string; meta: any; error: string | null } | null>(null);
  const [formData, setFormData] = useState<Record<string, any>>({});
  const [outcome, setOutcome] = useState<{ query: string; value?: unknown; error?: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const ctrl = new AbortController();
    apiFetch(`/metadata${modelQuery}`, { signal: ctrl.signal })
      .then(async res => {
        const data = await res.json().catch(() => null);
        if (!res.ok && res.status !== 404) throw new Error(errorMessage(data, res.status, "Could not load the model"));
        const init: Record<string, any> = {};
        Object.entries(data?.features ?? {}).forEach(([col, spec]: [string, any]) => {
          init[col] = spec.sample ?? (spec.type === "number" ? 0 : "");
        });
        setFormData(init);
        setOutcome(null);
        setLoaded({ query: modelQuery, meta: data, error: null });
      })
      .catch(e => {
        if (!ctrl.signal.aborted) setLoaded({ query: modelQuery, meta: null, error: e instanceof Error ? e.message : "Could not load the model." });
      });
    return () => ctrl.abort();
  }, [modelQuery]);

  const current = loaded?.query === modelQuery ? loaded : null;
  const meta = current?.meta;
  const result = outcome?.query === modelQuery ? outcome : null;

  const predict = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const res = await apiFetch(`/predict${modelQuery}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ data: [formData] }),
      });
      const body = await res.json().catch(() => null);
      if (!res.ok) throw new Error(errorMessage(body, res.status, "Prediction failed"));
      setOutcome({ query: modelQuery, value: body.predictions?.[0] });
    } catch (err) {
      setOutcome({ query: modelQuery, error: err instanceof Error ? err.message : "Prediction failed." });
    } finally {
      setBusy(false);
    }
  };

  const shown = typeof result?.value === "number" && !Number.isInteger(result.value) ? result.value.toFixed(2) : String(result?.value ?? "");

  return (
    <>
      <PageHeader title="Predict" description="Try one case against the live version of a model. Pick a different model on the Models page." />
      {!current ? <Loading />
        : current.error ? <Notice tone="error">{current.error}</Notice>
        : !meta?.available ? (
          <EmptyState icon={<Zap className="w-7 h-7" />} title="No live model yet"
            action={<ButtonLink href="/studio/train">Train a model</ButtonLink>}>
            Once a model is trained you can score cases here or through the API.
          </EmptyState>
        ) : (
          <div className="grid lg:grid-cols-3 gap-6 items-start">
            <Panel className="lg:col-span-2" title="Case details" description={`${algorithmName(meta.model_name)}, ${meta.task_type}`}>
              <form onSubmit={predict} className="space-y-4">
                <div className="grid sm:grid-cols-2 gap-3">
                  {Object.entries(meta.features).map(([col, spec]: [string, any]) => (
                    <Field key={col} label={col} htmlFor={`f-${col}`}>
                      {spec.type === "text" && !spec.values ? (
                        <input id={`f-${col}`} type="text" value={formData[col] ?? ""} className={inputClass}
                          onChange={(e) => setFormData(p => ({ ...p, [col]: e.target.value }))} />
                      ) : spec.type === "text" ? (
                        <select id={`f-${col}`} value={formData[col] ?? ""} className={inputClass}
                          onChange={(e) => setFormData(p => ({ ...p, [col]: e.target.value }))}>
                          {(spec.values || []).map((v: string) => <option key={v} value={v}>{v}</option>)}
                        </select>
                      ) : (
                        <input id={`f-${col}`} type="number" step="any" value={formData[col] ?? ""} className={inputClass}
                          onChange={(e) => setFormData(p => ({ ...p, [col]: e.target.value === "" ? "" : Number(e.target.value) }))} />
                      )}
                    </Field>
                  ))}
                </div>
                <Button type="submit" loading={busy}>Predict</Button>
              </form>
            </Panel>
            <Panel title="Prediction">
              <div aria-live="polite">
                {result?.error ? <Notice tone="error">{result.error}</Notice>
                  : result ? (
                    <>
                      <p className="text-[13px] text-muted">{meta.target_col ?? "Predicted value"}</p>
                      <p className="text-3xl font-semibold break-words">{shown}</p>
                    </>
                  ) : <p className="text-sm text-muted">Fill in the case and press Predict.</p>}
              </div>
            </Panel>
          </div>
        )}
    </>
  );
}
