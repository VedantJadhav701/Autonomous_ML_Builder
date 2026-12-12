"use client";

import React, { useEffect, useState } from "react";
import { Boxes, Check, Copy, Trash2 } from "lucide-react";
import { algorithmName, Badge, Button, ButtonLink, cn, EmptyState, inputClass, Loading, Notice, PageHeader, Panel, tableClass, tdClass, thClass } from "@/components/ui";
import { useStudio, type ModelSummary } from "../StudioContext";
import { API_BASE, apiFetch, errorMessage } from "@/lib/api";

interface VersionRow {
  id: string;
  version_no: number;
  model_name: string;
  metrics: Record<string, number | null>;
  summary: { n_samples?: number; training_time_sec?: number };
  created_at: number;
  is_active: boolean;
  has_policy: boolean;
}
interface ModelDetail extends ModelSummary {
  versions: VersionRow[];
}
interface ApiKeyRow {
  id: string;
  name: string;
  prefix: string;
  created_at: number;
  last_used_at: number | null;
}

const when = (t: number | null) => (t ? new Date(t * 1000).toLocaleString() : "never");
const score = (m: Record<string, number | null> | null | undefined) => {
  const v = m?.F1_Score ?? m?.R2_Score;
  return typeof v === "number" ? v.toFixed(3) : "–";
};

export default function ModelsPage() {
  const { models, refreshModels, selectedModelId, setSelectedModelId } = useStudio();

  const [focusChoice, setFocusChoice] = useState<string | null>(null);
  const focusId = (focusChoice && models.some(m => m.id === focusChoice) ? focusChoice : null)
    ?? (selectedModelId && models.some(m => m.id === selectedModelId) ? selectedModelId : null)
    ?? models[0]?.id ?? null;

  const [detail, setDetail] = useState<{ id: string; model: ModelDetail; keys: ApiKeyRow[] } | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!focusId) return;
    let cancelled = false;
    (async () => {
      try {
        const [mRes, kRes] = await Promise.all([apiFetch(`/models/${focusId}`), apiFetch(`/models/${focusId}/keys`)]);
        if (!mRes.ok) throw new Error(errorMessage(await mRes.json().catch(() => null), mRes.status, "Could not load the model"));
        const model: ModelDetail = await mRes.json();
        const keys: ApiKeyRow[] = kRes.ok ? (await kRes.json()).keys ?? [] : [];
        if (!cancelled) { setDetail({ id: focusId, model, keys }); setLoadError(null); }
      } catch (e) {
        if (!cancelled) setLoadError(e instanceof Error ? e.message : "Could not load the model.");
      }
    })();
    return () => { cancelled = true; };
  }, [focusId, reload]);

  const loading = !!focusId && detail?.id !== focusId && !loadError;
  const current = detail && detail.id === focusId ? detail : null;

  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [newKeyName, setNewKeyName] = useState("");
  const [shownKey, setShownKey] = useState<{ modelId: string; key: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);

  async function run(label: string, fn: () => Promise<void>) {
    setBusy(label);
    setActionError(null);
    try {
      await fn();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Something went wrong.");
    } finally {
      setBusy(null);
    }
  }

  async function call(path: string, init: RequestInit, fallback: string) {
    const res = await apiFetch(path, init);
    const body = await res.json().catch(() => null);
    if (!res.ok) throw new Error(errorMessage(body, res.status, fallback));
    return body;
  }

  const activate = (modelId: string, versionId: string) => run(`activate:${versionId}`, async () => {
    await call(`/models/${modelId}/activate`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ version_id: versionId }),
    }, "Could not switch versions");
    setReload(n => n + 1);
    await refreshModels();
  });

  const createKey = (modelId: string) => run("key", async () => {
    const body = await call(`/models/${modelId}/keys`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: newKeyName.trim() || "API key" }),
    }, "Could not create the key");
    setShownKey({ modelId, key: body.key });
    setNewKeyName("");
    setReload(n => n + 1);
  });

  const revokeKey = (keyId: string) => run(`revoke:${keyId}`, async () => {
    await call(`/keys/${keyId}`, { method: "DELETE" }, "Could not revoke the key");
    setShownKey(null); // never keep showing a key that no longer works
    setReload(n => n + 1);
  });

  const deleteModel = (modelId: string) => run("delete", async () => {
    await call(`/models/${modelId}`, { method: "DELETE" }, "Could not delete the model");
    setConfirmDelete(null);
    setShownKey(null);
    if (selectedModelId === modelId) setSelectedModelId(null);
    setFocusChoice(null);
    setDetail(null);
    await refreshModels();
  });

  const keyForThisModel = shownKey && shownKey.modelId === focusId ? shownKey.key : null;
  const curl = focusId
    ? `curl -X POST ${API_BASE}/predict \\\n  -H "X-API-Key: ${keyForThisModel ?? "<your key>"}" \\\n  -H "Content-Type: application/json" \\\n  -d '{"data": [{ ...one case, same columns as training... }]}'`
    : "";

  return (
    <>
      <PageHeader title="Models" description="Every model you trained, its versions, and the keys apps use to call it." />

      {models.length === 0 ? (
        <EmptyState icon={<Boxes className="w-7 h-7" />} title="No models yet"
          action={<ButtonLink href="/studio/clean">Add your data</ButtonLink>}>
          Train your first model and it will show up here, with every later version.
        </EmptyState>
      ) : (
        <div className="grid lg:grid-cols-4 gap-6 items-start">
          <nav aria-label="Your models" className="bg-surface border border-line rounded-lg p-1.5 space-y-0.5">
            {models.map(m => (
              <button key={m.id} type="button" onClick={() => { setFocusChoice(m.id); setConfirmDelete(null); setActionError(null); }}
                aria-current={m.id === focusId ? "true" : undefined}
                className={cn("w-full text-left px-3 py-2.5 rounded-md cursor-pointer", m.id === focusId ? "bg-brand-tint" : "hover:bg-canvas")}>
                <p className="text-sm font-semibold truncate">{m.name}</p>
                <p className="text-xs text-muted truncate">Predicts {m.target_col}</p>
                <p className="text-xs text-subtle">v{m.active_version_no ?? "–"} live, score {score(m.metrics)}</p>
              </button>
            ))}
          </nav>

          <div className="lg:col-span-3 space-y-5 min-w-0">
            {loadError && <Notice tone="error">{loadError}</Notice>}
            {loading && <Loading />}
            {actionError && <Notice tone="error">{actionError}</Notice>}

            {current && (
              <>
                <div className="flex items-center justify-between gap-4 flex-wrap">
                  <div>
                    <h2 className="text-lg font-semibold">{current.model.name}</h2>
                    <p className="text-[13px] text-muted">{current.model.task_type}, predicts <b className="text-ink">{current.model.target_col}</b>, created {when(current.model.created_at)}</p>
                  </div>
                  <div className="flex items-center gap-2">
                    <Button variant="secondary" size="sm" onClick={() => setSelectedModelId(current.model.id)}>
                      {selectedModelId === current.model.id ? "Used in Predict" : "Use in Predict"}
                    </Button>
                    {confirmDelete === current.model.id ? (
                      <Button variant="danger" size="sm" loading={busy === "delete"} onClick={() => deleteModel(current.model.id)}>
                        Click again to delete forever
                      </Button>
                    ) : (
                      <Button variant="ghost" size="sm" aria-label="Delete model" onClick={() => setConfirmDelete(current.model.id)}>
                        <Trash2 className="w-4 h-4" />
                      </Button>
                    )}
                  </div>
                </div>

                <Panel title="Versions" flush description="Switching is instant and reversible. Predictions use the live version, and its decision policy goes with it.">
                  <div className="overflow-x-auto">
                    <table className={tableClass}>
                      <caption className="sr-only">Versions of {current.model.name}, newest first</caption>
                      <thead>
                        <tr>
                          <th className={thClass}>Version</th><th className={thClass}>Algorithm</th>
                          <th className={`${thClass} text-right`}>Score</th><th className={`${thClass} text-right`}>Rows</th>
                          <th className={thClass}>Trained</th><th className={thClass}><span className="sr-only">Actions</span></th>
                        </tr>
                      </thead>
                      <tbody>
                        {current.model.versions.map(v => (
                          <tr key={v.id}>
                            <td className={`${tdClass} font-semibold whitespace-nowrap`}>
                              <span className="inline-flex items-center gap-1.5">
                                v{v.version_no}
                                {v.is_active && <Badge tone="good">Live</Badge>}
                                {v.has_policy && <Badge tone="brand">Policy</Badge>}
                              </span>
                            </td>
                            <td className={tdClass}>{algorithmName(v.model_name)}</td>
                            <td className={`${tdClass} text-right`}>{score(v.metrics)}</td>
                            <td className={`${tdClass} text-right`}>{v.summary.n_samples?.toLocaleString() ?? "–"}</td>
                            <td className={`${tdClass} text-muted`}>{when(v.created_at)}</td>
                            <td className={`${tdClass} text-right`}>
                              {!v.is_active && (
                                <Button variant="secondary" size="sm" loading={busy === `activate:${v.id}`} disabled={busy !== null}
                                  onClick={() => activate(current.model.id, v.id)}>
                                  {v.version_no < current.model.versions[0].version_no ? "Roll back to this" : "Make live"}
                                </Button>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </Panel>

                <Panel title="API keys" description="A key can only run predictions on this model. It can’t train, delete or read anything else.">
                  <div className="space-y-4">
                    {keyForThisModel && (
                      <Notice tone="warn">
                        <p className="font-semibold mb-2">Copy your key now. It won&apos;t be shown again.</p>
                        <div className="flex items-center gap-2">
                          <code className="flex-1 min-w-0 truncate px-2 py-1.5 rounded bg-surface border border-line font-mono text-xs">{keyForThisModel}</code>
                          <Button variant="secondary" size="sm" aria-label="Copy key"
                            onClick={() => { navigator.clipboard.writeText(keyForThisModel).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }, () => undefined); }}>
                            {copied ? <Check className="w-4 h-4" /> : <Copy className="w-4 h-4" />}
                          </Button>
                        </div>
                      </Notice>
                    )}

                    <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); createKey(current.model.id); }}>
                      <input value={newKeyName} onChange={(e) => setNewKeyName(e.target.value)} maxLength={80} aria-label="Key name"
                        placeholder="Key name, e.g. production" className={inputClass} />
                      <Button type="submit" loading={busy === "key"} disabled={busy !== null}>Create key</Button>
                    </form>

                    {current.keys.length === 0 ? (
                      <p className="text-sm text-muted">No keys yet.</p>
                    ) : (
                      <ul className="divide-y divide-line">
                        {current.keys.map(k => (
                          <li key={k.id} className="py-2.5 flex items-center justify-between gap-3">
                            <div className="min-w-0">
                              <p className="text-sm font-semibold truncate">{k.name}</p>
                              <p className="text-xs text-muted">{k.prefix}…, created {when(k.created_at)}, last used {when(k.last_used_at)}</p>
                            </div>
                            <Button variant="secondary" size="sm" disabled={busy !== null} onClick={() => revokeKey(k.id)}>Revoke</Button>
                          </li>
                        ))}
                      </ul>
                    )}
                    <pre className="p-3.5 rounded-md bg-ink text-white/90 font-mono text-xs overflow-x-auto">{curl}</pre>
                  </div>
                </Panel>
              </>
            )}
          </div>
        </div>
      )}
    </>
  );
}
