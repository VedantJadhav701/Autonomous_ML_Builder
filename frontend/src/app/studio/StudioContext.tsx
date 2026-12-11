"use client";

import React, { createContext, useContext, useState, useEffect, useCallback, useRef } from "react";
import { apiFetch, errorMessage } from "@/lib/api";

export interface ModelSummary {
  id: string;
  name: string;
  task_type: string;
  target_col: string;
  created_at: number;
  updated_at: number;
  active_version_id: string | null;
  active_version_no: number | null;
  metrics: Record<string, number | null> | null;
}

/* eslint-disable @typescript-eslint/no-explicit-any */
interface StudioContextType {
  // Data State
  csvBytes: File | null;
  setCsvBytes: (f: File | null) => void;
  csvHeaders: string[];
  setCsvHeaders: (h: string[]) => void;
  csvRows: any[];
  setCsvRows: (r: any[]) => void;

  // Training State
  targetCol: string;
  setTargetCol: (t: string) => void;
  excludedCols: string[];
  setExcludedCols: (c: string[]) => void;
  suggestedTarget: string | null;
  setSuggestedTarget: (t: string | null) => void;
  jobId: string | null;
  jobStatus: any;
  results: any;
  trainErr: string | null;
  startTraining: (aggressive?: boolean) => Promise<void>;

  // Models (each customer's own)
  models: ModelSummary[];
  refreshModels: () => Promise<void>;
  /** Model used by Inference. null = the server's default (your most recently updated live model). */
  selectedModelId: string | null;
  setSelectedModelId: (id: string | null) => void;
  /** Where the next training run goes: null = create a new model. */
  trainModelId: string | null;
  setTrainModelId: (id: string | null) => void;
  newModelName: string;
  setNewModelName: (n: string) => void;

  // Health/Alerts
  health: any;
  alerts: any[];
  latency: number | null;
  refreshHealth: () => void;
}

const StudioContext = createContext<StudioContextType | undefined>(undefined);

export function StudioProvider({ children }: { children: React.ReactNode }) {
  const [csvBytes, setCsvBytes] = useState<File | null>(null);
  const [csvHeaders, setCsvHeaders] = useState<string[]>([]);
  const [csvRows, setCsvRows] = useState<any[]>([]);

  const [targetCol, setTargetColRaw] = useState("");
  // Exclusions belong to one file + one target: for any other file or target they read as empty.
  const [exclusion, setExclusion] = useState<{ file: File | null; target: string; cols: string[] }>(
    { file: null, target: "", cols: [] });
  const excludedCols = exclusion.file === csvBytes && exclusion.target === targetCol ? exclusion.cols : [];
  const setExcludedCols = useCallback(
    (cols: string[]) => setExclusion({ file: csvBytes, target: targetCol, cols }), [csvBytes, targetCol]);
  // Choosing a different target throws the exclusions away for good (they must not come back on return).
  const setTargetCol = useCallback((t: string) => {
    setTargetColRaw(t);
    setExclusion({ file: null, target: "", cols: [] });
  }, []);
  const [suggestedTarget, setSuggestedTarget] = useState<string | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [jobStatus, setJobStatus] = useState<any>(null);
  const [results, setResults] = useState<any>(null);
  const [trainErr, setTrainErr] = useState<string | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const [models, setModels] = useState<ModelSummary[]>([]);
  const [selectedModelId, setSelectedModelId] = useState<string | null>(null);
  const [trainModelId, setTrainModelId] = useState<string | null>(null);
  const [newModelName, setNewModelName] = useState("");

  const [health, setHealth] = useState<any>(null);
  const [alerts, setAlerts] = useState<any[]>([]);
  const [latency, setLatency] = useState<number | null>(null);

  const refreshModels = useCallback(async () => {
    try {
      const res = await apiFetch("/models");
      if (res.ok) setModels((await res.json()).models ?? []);
    } catch {
      /* offline: keep the last list */
    }
  }, []);

  const refreshHealth = useCallback(async () => {
    const t0 = Date.now();
    const q = selectedModelId ? `?model_id=${encodeURIComponent(selectedModelId)}` : "";
    try {
      const [hRes, aRes] = await Promise.all([apiFetch("/health"), apiFetch(`/alerts${q}`)]);
      setLatency(Date.now() - t0);
      if (hRes.ok) setHealth(await hRes.json());
      if (aRes.ok) {
        const ad = await aRes.json();
        setAlerts(ad.alerts || []);
      } else {
        setAlerts([]);
      }
    } catch {
      setHealth(null);
    }
  }, [selectedModelId]);

  useEffect(() => {
    const first = setTimeout(refreshHealth, 0); // first poll right away, outside the effect body
    const iv = setInterval(refreshHealth, 5000);
    return () => { clearTimeout(first); clearInterval(iv); };
  }, [refreshHealth]);

  useEffect(() => {
    const first = setTimeout(refreshModels, 0);
    return () => clearTimeout(first);
  }, [refreshModels]);

  useEffect(() => () => { if (pollRef.current) clearInterval(pollRef.current); }, []);

  const startTraining = async (aggressive: boolean = false) => {
    if (!csvBytes || !targetCol) return;
    setTrainErr(null);
    setResults(null);
    setJobStatus(null);

    const form = new FormData();
    form.append("file", csvBytes);
    form.append("target_column", targetCol);
    form.append("task_type", "auto");
    form.append("exclude_columns", JSON.stringify(excludedCols));
    form.append("aggressive", aggressive.toString());
    // Same rule the Train page uses to show its picker: a stale choice for another target is ignored.
    const versionOf = models.find(m => m.id === trainModelId && m.target_col === targetCol);
    if (versionOf) form.append("model_id", versionOf.id);
    else if (newModelName.trim()) form.append("name", newModelName.trim());

    try {
      const res = await apiFetch("/train", { method: "POST", body: form });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        throw new Error(errorMessage(body, res.status, "Failed to start training"));
      }
      const { job_id } = await res.json();
      setJobId(job_id);
      setJobStatus({ status: "queued", stage: "Queued", progress: 0 });

      if (pollRef.current) clearInterval(pollRef.current);
      pollRef.current = setInterval(async () => {
        try {
          const sRes = await apiFetch(`/status/${job_id}`);
          if (!sRes.ok) {
            if (sRes.status === 401 || sRes.status === 404) {
              if (pollRef.current) clearInterval(pollRef.current);
              setTrainErr(errorMessage(await sRes.json().catch(() => null), sRes.status, "Lost track of the training job"));
            }
            return;
          }
          const s = await sRes.json();
          setJobStatus(s);
          if (s.status === "done") {
            if (pollRef.current) clearInterval(pollRef.current);
            const rRes = await apiFetch(`/results/${job_id}`);
            if (rRes.ok) {
              const r = await rRes.json();
              setResults(r);
              if (r.model_id) setSelectedModelId(r.model_id);
              refreshModels();
            } else {
              setTrainErr(errorMessage(await rRes.json().catch(() => null), rRes.status, "Could not load results"));
            }
          } else if (s.status === "failed") {
            if (pollRef.current) clearInterval(pollRef.current);
            setTrainErr(s.error || "Training failed.");
          }
        } catch {
          /* network blip: keep polling */
        }
      }, 1500);
    } catch (e: unknown) {
      setTrainErr(e instanceof Error ? e.message : "Failed to start training.");
    }
  };

  return (
    <StudioContext.Provider value={{
      csvBytes, setCsvBytes, csvHeaders, setCsvHeaders, csvRows, setCsvRows,
      targetCol, setTargetCol, excludedCols, setExcludedCols, suggestedTarget, setSuggestedTarget,
      jobId, jobStatus, results, trainErr, startTraining,
      models, refreshModels, selectedModelId, setSelectedModelId,
      trainModelId, setTrainModelId, newModelName, setNewModelName,
      health, alerts, latency, refreshHealth,
    }}>
      {children}
    </StudioContext.Provider>
  );
}

export function useStudio() {
  const context = useContext(StudioContext);
  if (context === undefined) throw new Error("useStudio must be used within a StudioProvider");
  return context;
}
