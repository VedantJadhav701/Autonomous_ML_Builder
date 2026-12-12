"use client";

import { CheckCircle2, Circle, Database, Loader2 } from "lucide-react";
import { algorithmName, Button, ButtonLink, EmptyState, Field, inputClass, Notice, PageHeader, Panel } from "@/components/ui";
import { useStudio } from "../StudioContext";
import { useRouter } from "next/navigation";
import DataHealthPanel from "./DataHealthPanel";

// The same stages, in the same order, that the engine reports while it works.
const STAGES = ["Profiling data", "Preparing features", "Choosing a model", "Training and tuning", "Evaluating", "Saving the model"];

export default function TrainPage() {
  const {
    csvBytes, csvHeaders, targetCol, setTargetCol, suggestedTarget, startTraining, jobStatus, results, trainErr,
    models, trainModelId, setTrainModelId, newModelName, setNewModelName,
  } = useStudio();
  const router = useRouter();
  // A new version must predict the same column as its model, so only offer models that match.
  const compatibleModels = models.filter(m => m.target_col === targetCol);
  const chosenModelId = compatibleModels.some(m => m.id === trainModelId) ? trainModelId : null;

  const isRunning = jobStatus?.status === "running" || jobStatus?.status === "queued";

  const stepNow: number = isRunning ? jobStatus?.step ?? 0 : results ? STAGES.length + 1 : 0;

  return (
    <>
      <PageHeader title="Train" description="Pick what to predict, check the data, then train."
        actions={csvBytes && (
          <Button onClick={() => startTraining(false)} loading={isRunning}>
            {isRunning ? "Training…" : "Start training"}
          </Button>
        )} />

      {!csvBytes ? (
        <EmptyState icon={<Database className="w-7 h-7" />} title="Add data first"
          action={<ButtonLink href="/studio/clean">Add your data</ButtonLink>}>
          Training needs a file of past cases with their outcomes.
        </EmptyState>
      ) : (
        <div className="grid lg:grid-cols-3 gap-6 items-start">
          <Panel className="lg:col-span-2" title="Setup">
            <div className="space-y-5">
              <Field label="Column to predict" htmlFor="train-target">
                <select id="train-target" value={targetCol} onChange={(e) => setTargetCol(e.target.value)} className={inputClass}>
                  {csvHeaders.map(h => <option key={h} value={h}>{h}{h === suggestedTarget ? " (suggested)" : ""}</option>)}
                </select>
              </Field>

              <DataHealthPanel />

              <Field label="Save as" htmlFor="train-target-model"
                hint={chosenModelId ? "The new version goes live as soon as it finishes. You can roll back on the Models page." : undefined}>
                <select id="train-target-model" value={chosenModelId ?? ""} onChange={(e) => setTrainModelId(e.target.value || null)} className={inputClass}>
                  <option value="">A new model</option>
                  {compatibleModels.map(m => (
                    <option key={m.id} value={m.id}>New version of &quot;{m.name}&quot; (now v{m.active_version_no ?? "–"})</option>
                  ))}
                </select>
              </Field>
              {!chosenModelId && (
                <input value={newModelName} onChange={(e) => setNewModelName(e.target.value)} maxLength={120}
                  placeholder={`Model name (default: ${targetCol || "target"} model)`} aria-label="New model name" className={inputClass} />
              )}
              {trainErr && <Notice tone="error">{trainErr}</Notice>}
            </div>
          </Panel>

          <div className="space-y-4">
            <Panel title="Progress">
              <ol className="space-y-2.5" aria-live="polite">
                {STAGES.map((name, i) => {
                  const done = stepNow > i + 1, active = isRunning && stepNow === i + 1;
                  return (
                    <li key={name} className="flex items-center gap-2.5 text-[13px]">
                      {done ? <CheckCircle2 className="w-4 h-4 text-good" aria-label="Done" />
                        : active ? <Loader2 className="w-4 h-4 text-brand animate-spin" aria-label="In progress" />
                        : <Circle className="w-4 h-4 text-line-strong" aria-label="Waiting" />}
                      <span className={active ? "font-semibold" : done ? "" : "text-muted"}>{name}</span>
                    </li>
                  );
                })}
              </ol>
              {isRunning && (
                <div className="mt-4 space-y-1.5">
                  <div className="h-1.5 rounded-full bg-line overflow-hidden">
                    <div className="h-full bg-brand transition-[width] duration-500" style={{ width: `${jobStatus?.progress ?? 0}%` }} />
                  </div>
                  <p className="text-xs text-muted">
                    {jobStatus?.status === "queued" ? "Waiting in the queue" : `${jobStatus?.progress ?? 0}%`}
                    {jobStatus?.eta_seconds ? `, about ${jobStatus.eta_seconds}s left` : ""}
                  </p>
                </div>
              )}
            </Panel>

            {results && (
              <Notice tone="ok">
                <p className="font-semibold">Training Successful</p>
                <p className="text-muted mb-2">{algorithmName(results.model_name)} model is ready.</p>
                <Button size="sm" onClick={() => router.push("/studio/visualize")}>View results</Button>
              </Notice>
            )}
          </div>
        </div>
      )}
    </>
  );
}
