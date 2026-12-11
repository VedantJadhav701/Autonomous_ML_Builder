"use client";

import React, { useEffect, useState } from "react";
import { Boxes, Check, Copy, History, KeyRound, Loader2, Rocket, Trash2, AlertTriangle, RotateCcw } from "lucide-react";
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
    <div className="space-y-8 animate-in fade-in duration-500 pb-24">
      <div className="space-y-1">
        <h1 className="text-3xl font-black italic tracking-tight">Models</h1>
        <p className="text-zinc-500 font-medium">Every model you trained, its versions, and the keys apps use to call it.</p>
      </div>

      {models.length === 0 ? (
        <div className="p-16 rounded-[40px] border border-dashed border-white/10 bg-white/[0.01] flex flex-col items-center text-center space-y-4">
          <div className="w-16 h-16 rounded-3xl bg-zinc-800/50 flex items-center justify-center text-zinc-500"><Boxes className="w-8 h-8" /></div>
          <h3 className="text-xl font-bold italic">No models yet</h3>
          <p className="text-sm text-zinc-500 max-w-md">Train your first model and it will show up here, with every later version.</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-4 gap-6">
          {/* Model list */}
          <nav aria-label="Your models" className="p-4 rounded-3xl border border-white/5 bg-white/[0.02] space-y-2 h-fit">
            {models.map(m => (
              <button key={m.id} type="button" onClick={() => { setFocusChoice(m.id); setConfirmDelete(null); setActionError(null); }}
                aria-current={m.id === focusId ? "true" : undefined}
                className={`w-full text-left p-3 rounded-xl border transition-colors ${m.id === focusId ? "border-blue-500/40 bg-blue-600/10" : "border-transparent hover:bg-white/[0.04]"}`}>
                <p className="text-sm font-bold truncate">{m.name}</p>
                <p className="text-[11px] text-zinc-500 truncate">{m.task_type} · predicts {m.target_col}</p>
                <p className="text-[11px] text-zinc-400 tabular-nums">v{m.active_version_no ?? "–"} live · score {score(m.metrics)}</p>
              </button>
            ))}
          </nav>

          {/* Detail */}
          <section className="xl:col-span-3 space-y-6">
            {loadError && <Notice>{loadError}</Notice>}
            {loading && (
              <div className="h-40 flex items-center justify-center gap-3 text-zinc-500 text-sm font-bold">
                <Loader2 className="w-4 h-4 animate-spin" /> Loading…
              </div>
            )}
            {actionError && <Notice>{actionError}</Notice>}

            {current && (
              <>
                <div className="flex items-center justify-between gap-4 flex-wrap">
                  <div>
                    <h2 className="text-xl font-black italic">{current.model.name}</h2>
                    <p className="text-xs text-zinc-500">{current.model.task_type} · predicts <b className="text-zinc-300">{current.model.target_col}</b> · created {when(current.model.created_at)}</p>
                  </div>
                  <div className="flex items-center gap-2">
                    <button type="button" onClick={() => setSelectedModelId(current.model.id)}
                      className={`h-10 px-4 rounded-xl text-xs font-black italic border ${selectedModelId === current.model.id ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400" : "border-white/10 bg-white/5 text-zinc-300 hover:bg-white/10"}`}>
                      {selectedModelId === current.model.id ? "Used in Inference" : "Use in Inference"}
                    </button>
                    {confirmDelete === current.model.id ? (
                      <button type="button" onClick={() => deleteModel(current.model.id)} disabled={busy === "delete"}
                        className="h-10 px-4 rounded-xl text-xs font-black italic bg-red-600 hover:bg-red-500 disabled:opacity-50 flex items-center gap-2">
                        {busy === "delete" && <Loader2 className="w-3.5 h-3.5 animate-spin" />} Click again to delete forever
                      </button>
                    ) : (
                      <button type="button" onClick={() => setConfirmDelete(current.model.id)} aria-label="Delete model"
                        className="h-10 w-10 rounded-xl border border-white/10 bg-white/5 hover:bg-red-500/10 hover:text-red-400 flex items-center justify-center">
                        <Trash2 className="w-4 h-4" />
                      </button>
                    )}
                  </div>
                </div>

                {/* Versions */}
                <div className="p-6 rounded-3xl border border-white/5 bg-white/[0.02] space-y-4">
                  <div className="flex items-center gap-2 text-zinc-400"><History className="w-4 h-4" /><h3 className="text-xs font-black uppercase tracking-widest">Versions</h3></div>
                  <table className="w-full text-xs">
                    <caption className="sr-only">Versions of {current.model.name}, newest first</caption>
                    <thead>
                      <tr className="text-left text-zinc-500">
                        <th className="py-1 font-bold">Version</th><th className="py-1 font-bold">Algorithm</th>
                        <th className="py-1 font-bold text-right">Score</th><th className="py-1 font-bold text-right">Rows</th>
                        <th className="py-1 pl-6 font-bold">Trained</th><th className="py-1" />
                      </tr>
                    </thead>
                    <tbody className="tabular-nums">
                      {current.model.versions.map(v => (
                        <tr key={v.id} className="border-t border-white/5">
                          <td className="py-2 font-bold">
                            v{v.version_no}
                            {v.is_active && <span className="ml-2 px-2 py-0.5 rounded-md bg-emerald-500/10 border border-emerald-500/20 text-[9px] font-black uppercase tracking-wider text-emerald-400">Live</span>}
                            {v.has_policy && <span className="ml-2 px-2 py-0.5 rounded-md bg-blue-500/10 border border-blue-500/20 text-[9px] font-black uppercase tracking-wider text-blue-400">Policy</span>}
                          </td>
                          <td className="py-2 text-zinc-300">{v.model_name}</td>
                          <td className="py-2 text-right text-white font-bold">{score(v.metrics)}</td>
                          <td className="py-2 text-right text-zinc-400">{v.summary.n_samples?.toLocaleString() ?? "–"}</td>
                          <td className="py-2 pl-6 text-zinc-500">{when(v.created_at)}</td>
                          <td className="py-2 text-right">
                            {!v.is_active && (
                              <button type="button" onClick={() => activate(current.model.id, v.id)} disabled={busy !== null}
                                className="h-8 px-3 rounded-lg border border-white/10 bg-white/5 hover:bg-white/10 disabled:opacity-50 text-[11px] font-bold inline-flex items-center gap-1.5">
                                {busy === `activate:${v.id}` ? <Loader2 className="w-3 h-3 animate-spin" /> : v.version_no < current.model.versions[0].version_no ? <RotateCcw className="w-3 h-3" /> : <Rocket className="w-3 h-3" />}
                                {v.version_no < current.model.versions[0].version_no ? "Roll back to this" : "Make live"}
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p className="text-[11px] text-zinc-500">Switching is instant and reversible. Predictions use the live version; its decision policy goes with it.</p>
                </div>

                {/* API keys */}
                <div className="p-6 rounded-3xl border border-white/5 bg-white/[0.02] space-y-4">
                  <div className="flex items-center gap-2 text-zinc-400"><KeyRound className="w-4 h-4" /><h3 className="text-xs font-black uppercase tracking-widest">API keys</h3></div>
                  <p className="text-[11px] text-zinc-500">A key can only run predictions on this model. It can&apos;t train, delete or read anything else.</p>

                  {keyForThisModel && (
                    <div className="p-4 rounded-xl border border-amber-500/30 bg-amber-500/10 space-y-2" role="status">
                      <p className="text-xs font-bold text-amber-200">Copy your key now. It won&apos;t be shown again.</p>
                      <div className="flex items-center gap-2">
                        <code className="flex-1 min-w-0 truncate p-2 rounded-lg bg-black/50 text-[11px] text-zinc-200">{keyForThisModel}</code>
                        <button type="button" aria-label="Copy key"
                          onClick={() => { navigator.clipboard.writeText(keyForThisModel).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }, () => undefined); }}
                          className="p-2 rounded-lg bg-white/10 hover:bg-white/20">{copied ? <Check className="w-4 h-4" /> : <Copy className="w-4 h-4" />}</button>
                      </div>
                    </div>
                  )}

                  <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); createKey(current.model.id); }}>
                    <input value={newKeyName} onChange={(e) => setNewKeyName(e.target.value)} maxLength={80} aria-label="Key name"
                      placeholder="Key name, e.g. production"
                      className="flex-1 h-10 px-3 bg-white/[0.03] border border-white/10 rounded-lg text-sm outline-none focus:ring-2 focus:ring-blue-500" />
                    <button type="submit" disabled={busy !== null}
                      className="h-10 px-4 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-xs font-black italic flex items-center gap-2">
                      {busy === "key" && <Loader2 className="w-3.5 h-3.5 animate-spin" />} Create key
                    </button>
                  </form>

                  {current.keys.length === 0 ? (
                    <p className="text-xs text-zinc-600">No keys yet.</p>
                  ) : (
                    <ul className="divide-y divide-white/5">
                      {current.keys.map(k => (
                        <li key={k.id} className="py-2 flex items-center justify-between gap-3 text-xs">
                          <div className="min-w-0">
                            <p className="font-bold truncate">{k.name}</p>
                            <p className="text-zinc-500 tabular-nums">{k.prefix}… · created {when(k.created_at)} · last used {when(k.last_used_at)}</p>
                          </div>
                          <button type="button" onClick={() => revokeKey(k.id)} disabled={busy !== null}
                            className="h-8 px-3 rounded-lg border border-white/10 hover:bg-red-500/10 hover:text-red-400 disabled:opacity-50 text-[11px] font-bold">Revoke</button>
                        </li>
                      ))}
                    </ul>
                  )}
                  <pre className="p-4 rounded-xl bg-black/50 border border-white/5 text-[11px] text-zinc-300 overflow-x-auto">{curl}</pre>
                </div>
              </>
            )}
          </section>
        </div>
      )}
    </div>
  );
}

function Notice({ children }: { children: React.ReactNode }) {
  return (
    <div role="alert" className="p-4 rounded-xl border bg-red-500/10 border-red-500/20 text-red-300 text-xs font-medium flex gap-3">
      <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" aria-hidden />
      <div>{children}</div>
    </div>
  );
}
