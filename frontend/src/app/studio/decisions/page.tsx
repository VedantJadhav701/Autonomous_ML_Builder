"use client";

import React, { useEffect, useMemo, useState } from "react";
import { Scale, AlertTriangle, CheckCircle2, Loader2, Rocket, Info, Copy, Check } from "lucide-react";
import {
  LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid, ReferenceLine, ReferenceDot,
} from "recharts";
import { useStudio } from "../StudioContext";
import { API_BASE, apiFetch, errorMessage } from "@/lib/api";

// ── Types mirroring the /decision/simulate response ─────────────────────────

interface PolicyPoint {
  threshold: number | null;
  tp: number;
  fp: number;
  tn: number;
  fn: number;
  flagged_rate: number;
  precision: number | null;
  recall: number | null;
  value_per_case: number;
  value_per_period: number;
}

interface Simulation {
  n_holdout: number;
  n_events: number;
  event_rate: number;
  curve: PolicyPoint[];
  optimal: PolicyPoint;
  default: PolicyPoint;
  baselines: { act_on_none: PolicyPoint; act_on_all: PolicyPoint };
  best_no_model_policy: "act_on_none" | "act_on_all";
  uplift_per_period: number;
  validated_value_per_period: number | null;
  validated_uplift_per_period: number | null;
  warnings: string[];
}

type CostField = "value_tp" | "value_tn" | "cost_fp" | "cost_fn" | "volume";
type CostInputs = Record<CostField, string>;

const CURRENCIES = {
  INR: { locale: "en-IN", label: "₹ INR" },
  USD: { locale: "en-US", label: "$ USD" },
  EUR: { locale: "en-IE", label: "€ EUR" },
} as const;
type Currency = keyof typeof CURRENCIES;

const PRESETS: { name: string; hint: string; values: CostInputs }[] = [
  { name: "Lending", hint: "Event = default. Flag = reject the loan.",
    values: { value_tp: "0", value_tn: "5000", cost_fp: "0", cost_fn: "50000", volume: "1000" } },
  { name: "Churn", hint: "Event = churn. Flag = send a retention offer.",
    values: { value_tp: "2000", value_tn: "0", cost_fp: "300", cost_fn: "0", volume: "5000" } },
  { name: "Fraud", hint: "Event = fraud. Flag = block for review.",
    values: { value_tp: "0", value_tn: "0", cost_fp: "150", cost_fn: "8000", volume: "20000" } },
];

const FIELDS: { key: CostField; label: string; help: string }[] = [
  { key: "value_tn", label: "Gain: correctly passed", help: "Cash you make when a normal case goes through (e.g. profit on a good loan)." },
  { key: "cost_fn", label: "Loss: missed event", help: "Cash you lose when an event slips through (e.g. a loan that defaults)." },
  { key: "value_tp", label: "Gain: event caught", help: "Cash you make or save by flagging a real event (e.g. a churner you retain)." },
  { key: "cost_fp", label: "Loss: false alarm", help: "Cash you lose by flagging a normal case (e.g. review cost, a wasted discount)." },
];

const MAX_MONEY = 1e12;

function parseInputs(inputs: CostInputs): { values: Record<CostField, number> | null; error: string | null } {
  const values = {} as Record<CostField, number>;
  for (const k of Object.keys(inputs) as CostField[]) {
    const raw = inputs[k].trim();
    const n = raw === "" ? 0 : Number(raw);
    if (!Number.isFinite(n) || n < 0 || n > MAX_MONEY) {
      return { values: null, error: "Amounts must be numbers between 0 and 1,000,000,000,000." };
    }
    values[k] = n;
  }
  if (values.volume <= 0) return { values: null, error: "Cases per month must be greater than 0." };
  if (values.value_tp === 0 && values.value_tn === 0 && values.cost_fp === 0 && values.cost_fn === 0) {
    return { values: null, error: "Enter at least one gain or loss to price the decisions." };
  }
  return { values, error: null };
}

function defaultEvent(labels: string[]): string {
  const preferred = labels.find(l => ["1", "1.0", "yes", "true"].includes(l.toLowerCase()));
  return preferred ?? labels[labels.length - 1] ?? "";
}

function pct(x: number | null): string {
  return x === null ? "–" : `${(x * 100).toFixed(1)}%`;
}

// ── Page ─────────────────────────────────────────────────────────────────────

export default function DecisionsPage() {
  const { results, jobId } = useStudio();

  const labels: string[] = useMemo(
    () => (Array.isArray(results?.class_labels) ? results.class_labels.map(String) : []),
    [results]
  );
  const supported = results?.decision_supported === true && labels.length === 2 && !!jobId;

  const [eventChoice, setEventChoice] = useState<string | null>(null);
  const eventClass = eventChoice !== null && labels.includes(eventChoice) ? eventChoice : defaultEvent(labels);

  const [inputs, setInputs] = useState<CostInputs>(PRESETS[0].values);
  const [currency, setCurrency] = useState<Currency>("INR");
  const { values, error: inputError } = useMemo(() => parseInputs(inputs), [inputs]);

  // Every simulation is tied to the exact request that produced it, so stale responses are never shown.
  const requestKey = values ? JSON.stringify({ jobId, eventClass, ...values }) : null;
  const [sim, setSim] = useState<{ key: string; data: Simulation } | null>(null);
  const [simError, setSimError] = useState<{ key: string; message: string } | null>(null);

  useEffect(() => {
    if (!supported || !requestKey || !values || !jobId) return;
    const ctrl = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const res = await apiFetch("/decision/simulate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ job_id: jobId, event_class: eventClass, ...values }),
          signal: ctrl.signal,
        });
        const body = await res.json().catch(() => null);
        if (!res.ok) throw new Error(errorMessage(body, res.status, "Simulation failed"));
        setSim({ key: requestKey, data: body as Simulation });
        setSimError(null);
      } catch (e) {
        if (ctrl.signal.aborted) return;
        setSimError({ key: requestKey, message: e instanceof Error ? e.message : "Simulation failed." });
      }
    }, 350);
    return () => { clearTimeout(timer); ctrl.abort(); };
  }, [supported, requestKey, values, jobId, eventClass]);

  const current = sim && sim.key === requestKey ? sim.data : null;
  const currentError = simError && simError.key === requestKey ? simError.message : null;
  const loading = supported && !!requestKey && !current && !currentError;

  const optimalIdx = current
    ? Math.max(0, current.curve.findIndex(p => Math.abs((p.threshold ?? -1) - (current.optimal.threshold ?? -2)) < 1e-9))
    : 0;
  const [selection, setSelection] = useState<{ key: string; idx: number } | null>(null);
  const selectedIdx = current && selection && selection.key === requestKey ? selection.idx : optimalIdx;
  const selected = current ? current.curve[selectedIdx] : null;
  const noModel = current ? current.baselines[current.best_no_model_policy] : null;

  const [apply, setApply] = useState<{ key: string; status: "saving" | "done" | "error"; message: string } | null>(null);
  const applyKey = requestKey && selected ? `${requestKey}|${selected.threshold}` : null;
  const applyState = apply && apply.key === applyKey ? apply : null;
  const [copied, setCopied] = useState(false);

  const money = useMemo(() => {
    const f = new Intl.NumberFormat(CURRENCIES[currency].locale, { style: "currency", currency, maximumFractionDigits: 0 });
    const signed = new Intl.NumberFormat(CURRENCIES[currency].locale, {
      style: "currency", currency, maximumFractionDigits: 0, signDisplay: "exceptZero",
    });
    const compact = new Intl.NumberFormat(CURRENCIES[currency].locale, {
      style: "currency", currency, notation: "compact", maximumFractionDigits: 1,
    });
    return { f: (x: number) => f.format(x), signed: (x: number) => signed.format(x), compact: (x: number) => compact.format(x) };
  }, [currency]);

  const applyPolicy = async () => {
    if (!values || !selected || selected.threshold === null || !applyKey || !jobId) return;
    const key = applyKey;
    setApply({ key, status: "saving", message: "" });
    try {
      const res = await apiFetch("/decision/policy", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: jobId, event_class: eventClass, threshold: selected.threshold, ...values }),
      });
      const body = await res.json().catch(() => null);
      if (!res.ok) throw new Error(errorMessage(body, res.status, "Could not apply the policy"));
      setApply({
        key, status: "done",
        message: body?.live
          ? `Live: flag "${eventClass}" when its probability is ${selected.threshold.toFixed(2)} or higher.`
          : `Saved for this version, but a different version is live. Make this version live on the Models page for the policy to take effect.`,
      });
    } catch (e) {
      setApply({ key, status: "error", message: e instanceof Error ? e.message : "Could not apply the policy." });
    }
  };

  const curlExample = `curl -X POST ${API_BASE}/decide${results?.model_id ? `?model_id=${results.model_id}` : ""} \\\n  -H "X-API-Key: <your key from the Models page>" \\\n  -H "Content-Type: application/json" \\\n  -d '{"data": [{ ...one case, same columns as training... }]}'`;

  // ── Empty / unsupported states ──
  if (!results) {
    return (
      <Shell>
        <EmptyCard icon={<Scale className="w-8 h-8" />} title="No model yet"
          text="Train a yes/no model first (for example loan default or churn). Then come back here to price every decision in money." />
      </Shell>
    );
  }
  if (!supported) {
    const reason = results.decision_reason
      ?? (results.decision_supported === undefined
        ? "The connected engine is an older version without the decision simulator. Deploy the latest backend."
        : "The decision simulator is not available for this model.");
    return (
      <Shell>
        <EmptyCard icon={<Info className="w-8 h-8" />} title="Decision simulator unavailable" text={reason} />
      </Shell>
    );
  }

  return (
    <Shell>
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
        {/* ── Business inputs ── */}
        <section className="p-6 rounded-3xl border border-white/5 bg-white/[0.02] space-y-6">
          <div className="space-y-2">
            <label htmlFor="event" className="text-[10px] font-black uppercase tracking-widest text-zinc-500">
              Outcome you want to catch
            </label>
            <select id="event" value={eventClass} onChange={e => setEventChoice(e.target.value)}
              className="w-full h-12 px-4 bg-white/[0.03] border border-white/10 rounded-xl text-sm font-bold focus:ring-2 focus:ring-blue-500 outline-none">
              {labels.map(l => <option key={l} value={l} className="bg-zinc-900">{results.target_col ?? "Target"} = {l}</option>)}
            </select>
            <p className="text-[11px] text-zinc-500">Cases the model flags as likely <b className="text-zinc-300">&quot;{eventClass}&quot;</b> get your action (reject, call, block…).</p>
          </div>

          <div className="space-y-2">
            <p className="text-[10px] font-black uppercase tracking-widest text-zinc-500">Start from a template</p>
            <div className="flex flex-wrap gap-2">
              {PRESETS.map(p => (
                <button key={p.name} type="button" title={p.hint} onClick={() => setInputs(p.values)}
                  className="px-3 h-8 rounded-lg border border-white/10 bg-white/[0.03] text-xs font-bold text-zinc-300 hover:bg-white/10">
                  {p.name}
                </button>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            {FIELDS.map(f => (
              <MoneyField key={f.key} id={f.key} label={f.label} help={f.help} value={inputs[f.key]}
                onChange={v => setInputs(prev => ({ ...prev, [f.key]: v }))} />
            ))}
          </div>

          <div className="grid grid-cols-2 gap-3">
            <MoneyField id="volume" label="Cases per month" help="How many cases you decide on each month."
              value={inputs.volume} onChange={v => setInputs(prev => ({ ...prev, volume: v }))} />
            <div className="space-y-1.5">
              <label htmlFor="currency" className="text-[10px] font-black uppercase tracking-widest text-zinc-500">Currency</label>
              <select id="currency" value={currency} onChange={e => setCurrency(e.target.value as Currency)}
                className="w-full h-10 px-3 bg-white/[0.03] border border-white/10 rounded-lg text-sm font-bold outline-none focus:ring-2 focus:ring-blue-500">
                {(Object.keys(CURRENCIES) as Currency[]).map(c => <option key={c} value={c} className="bg-zinc-900">{CURRENCIES[c].label}</option>)}
              </select>
            </div>
          </div>

          {inputError && <Notice tone="error">{inputError}</Notice>}
        </section>

        {/* ── Results ── */}
        <section className="xl:col-span-2 space-y-6">
          {currentError && <Notice tone="error">{currentError}</Notice>}
          {loading && !inputError && (
            <div className="h-40 flex items-center justify-center gap-3 text-zinc-500 text-sm font-bold">
              <Loader2 className="w-4 h-4 animate-spin" /> Pricing every threshold on held-out data…
            </div>
          )}

          {current && selected && noModel && (
            <>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                <StatTile label="Monthly gain vs. no model" value={money.signed(current.uplift_per_period)}
                  sub={`Best case: threshold chosen and scored on the same cases, vs. "${current.best_no_model_policy === "act_on_none" ? "flag nobody" : "flag everyone"}"`}
                  emphasis={current.validated_uplift_per_period === null} />
                <StatTile label="Validated monthly gain"
                  value={current.validated_uplift_per_period === null ? "–" : money.signed(current.validated_uplift_per_period)}
                  sub="Realistic: threshold picked on one half of the test data, scored on the other half"
                  emphasis={current.validated_uplift_per_period !== null} />
                <StatTile label="Monthly result, best threshold" value={money.f(current.optimal.value_per_period)}
                  sub={`Threshold ${current.optimal.threshold?.toFixed(2)} · flags ${pct(current.optimal.flagged_rate)} of cases`} />
              </div>

              <div className="p-6 rounded-3xl border border-white/5 bg-white/[0.02] space-y-4">
                <div className="flex items-baseline justify-between gap-4 flex-wrap">
                  <h2 className="font-bold italic">Monthly result by threshold</h2>
                  <p className="text-[11px] text-zinc-500">
                    Based on {current.n_holdout} held-out cases ({current.n_events} were &quot;{eventClass}&quot;) the model never saw in training.
                  </p>
                </div>
                <ValueChart sim={current} selectedIdx={selectedIdx} noModelValue={noModel.value_per_period}
                  fmt={money.f} fmtCompact={money.compact} />

                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <label htmlFor="threshold" className="text-[10px] font-black uppercase tracking-widest text-zinc-500">
                      Flag when probability ≥ <span className="text-white">{selected.threshold?.toFixed(2)}</span>
                    </label>
                    {selectedIdx !== optimalIdx && (
                      <button type="button" onClick={() => requestKey && setSelection({ key: requestKey, idx: optimalIdx })}
                        className="text-[11px] font-bold text-blue-400 hover:text-blue-300">Reset to best</button>
                    )}
                  </div>
                  <input id="threshold" type="range" min={0} max={current.curve.length - 1} step={1} value={selectedIdx}
                    onChange={e => requestKey && setSelection({ key: requestKey, idx: Number(e.target.value) })}
                    className="w-full accent-blue-500" />
                </div>

                <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                  <MiniStat label="Monthly result" value={money.f(selected.value_per_period)} />
                  <MiniStat label="Vs. no model" value={money.signed(selected.value_per_period - noModel.value_per_period)} />
                  <MiniStat label="Cases flagged" value={pct(selected.flagged_rate)} />
                  <MiniStat label={`"${eventClass}" caught`} value={pct(selected.recall)} />
                </div>
                <OutcomeTable p={selected} volume={values?.volume ?? 0} n={current.n_holdout} eventClass={eventClass} />
              </div>

              {current.warnings.length > 0 && (
                <Notice tone="warn">
                  <ul className="space-y-1">{current.warnings.map(w => <li key={w}>{w}</li>)}</ul>
                </Notice>
              )}

              <div className="p-6 rounded-3xl border border-blue-500/20 bg-blue-600/[0.04] space-y-4">
                <div className="flex items-center justify-between gap-4 flex-wrap">
                  <div>
                    <p className="font-bold italic">Make this the live decision policy</p>
                    <p className="text-xs text-zinc-500">The <code className="text-zinc-300">/decide</code> API will return act or pass for each case at threshold {selected.threshold?.toFixed(2)}.</p>
                  </div>
                  <button type="button" onClick={applyPolicy} disabled={applyState?.status === "saving" || !!inputError}
                    className="flex items-center gap-2 px-5 h-11 bg-blue-600 disabled:opacity-50 rounded-xl text-sm font-bold hover:bg-blue-500">
                    {applyState?.status === "saving" ? <Loader2 className="w-4 h-4 animate-spin" /> : <Rocket className="w-4 h-4" />}
                    Apply policy
                  </button>
                </div>
                {applyState?.status === "done" && (
                  <div className="space-y-3">
                    <Notice tone="ok">{applyState.message}</Notice>
                    <div className="relative">
                      <pre className="p-4 rounded-xl bg-black/50 border border-white/5 text-[11px] text-zinc-300 overflow-x-auto">{curlExample}</pre>
                      <button type="button" aria-label="Copy example request"
                        onClick={() => { navigator.clipboard.writeText(curlExample).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }, () => undefined); }}
                        className="absolute top-2 right-2 p-2 rounded-lg bg-white/5 hover:bg-white/10">
                        {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                      </button>
                    </div>
                  </div>
                )}
                {applyState?.status === "error" && <Notice tone="error">{applyState.message}</Notice>}
              </div>
            </>
          )}
        </section>
      </div>
    </Shell>
  );
}

// ── Sub-components ───────────────────────────────────────────────────────────

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="space-y-8 animate-in fade-in duration-500 pb-24">
      <div className="space-y-1">
        <h1 className="text-3xl font-black italic tracking-tight">Decision Simulator</h1>
        <p className="text-zinc-500 font-medium">Turn model scores into the policy that makes the most money, then make it live.</p>
      </div>
      {children}
    </div>
  );
}

function EmptyCard({ icon, title, text }: { icon: React.ReactNode; title: string; text: string }) {
  return (
    <div className="p-16 rounded-[40px] border border-dashed border-white/10 bg-white/[0.01] flex flex-col items-center text-center space-y-4">
      <div className="w-16 h-16 rounded-3xl bg-zinc-800/50 flex items-center justify-center text-zinc-500">{icon}</div>
      <h3 className="text-xl font-bold italic">{title}</h3>
      <p className="text-sm text-zinc-500 max-w-md">{text}</p>
    </div>
  );
}

function MoneyField({ id, label, help, value, onChange }:
  { id: string; label: string; help: string; value: string; onChange: (v: string) => void }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} title={help} className="text-[10px] font-black uppercase tracking-widest text-zinc-500 block truncate">{label}</label>
      <input id={id} type="number" inputMode="decimal" min={0} step="any" value={value} title={help}
        onChange={e => onChange(e.target.value)}
        className="w-full h-10 px-3 bg-white/[0.03] border border-white/10 rounded-lg text-sm font-bold outline-none focus:ring-2 focus:ring-blue-500" />
    </div>
  );
}

function StatTile({ label, value, sub, emphasis = false }: { label: string; value: string; sub: string; emphasis?: boolean }) {
  return (
    <div className={`p-5 rounded-2xl border space-y-1 ${emphasis ? "border-blue-500/30 bg-blue-600/10" : "border-white/5 bg-white/[0.02]"}`}>
      <p className="text-[10px] font-black uppercase tracking-widest text-zinc-500">{label}</p>
      <p className="text-2xl font-black tracking-tight text-white tabular-nums">{value}</p>
      <p className="text-[11px] text-zinc-500">{sub}</p>
    </div>
  );
}

function MiniStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="p-3 rounded-xl bg-white/[0.03] border border-white/5">
      <p className="text-[10px] font-black uppercase tracking-widest text-zinc-500 truncate">{label}</p>
      <p className="text-sm font-black text-white tabular-nums">{value}</p>
    </div>
  );
}

function OutcomeTable({ p, volume, n, eventClass }: { p: PolicyPoint; volume: number; n: number; eventClass: string }) {
  const scale = (c: number) => Math.round((c / n) * volume).toLocaleString();
  const rows: [string, number][] = [
    [`"${eventClass}" caught`, p.tp],
    ["False alarms", p.fp],
    ["Correctly passed", p.tn],
    [`"${eventClass}" missed`, p.fn],
  ];
  return (
    <table className="w-full text-xs">
      <caption className="sr-only">Expected outcomes per month at the selected threshold</caption>
      <thead>
        <tr className="text-zinc-500 text-left">
          <th className="font-bold py-1">Outcome</th>
          <th className="font-bold py-1 text-right">Per month (est.)</th>
          <th className="font-bold py-1 text-right">In test data</th>
        </tr>
      </thead>
      <tbody className="tabular-nums">
        {rows.map(([name, c]) => (
          <tr key={name} className="border-t border-white/5">
            <td className="py-1.5 text-zinc-300">{name}</td>
            <td className="py-1.5 text-right text-white font-bold">{scale(c)}</td>
            <td className="py-1.5 text-right text-zinc-500">{c}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function ValueChart({ sim, selectedIdx, noModelValue, fmt, fmtCompact }: {
  sim: Simulation; selectedIdx: number; noModelValue: number; fmt: (x: number) => string; fmtCompact: (x: number) => string;
}) {
  const data = sim.curve.map(p => ({ t: p.threshold ?? 0, value: p.value_per_period }));
  const sel = data[selectedIdx];
  return (
    <div className="h-64 w-full" role="img"
      aria-label={`Monthly result by threshold. Best threshold ${sim.optimal.threshold?.toFixed(2)} gives ${fmt(sim.optimal.value_per_period)}.`}>
      <ResponsiveContainer>
        <LineChart data={data} margin={{ top: 16, right: 16, bottom: 8, left: 8 }}>
          <CartesianGrid stroke="rgba(255,255,255,0.05)" vertical={false} />
          <XAxis dataKey="t" type="number" domain={[0, 1]} ticks={[0, 0.2, 0.4, 0.6, 0.8, 1]}
            stroke="#3f3f46" tick={{ fill: "#71717a", fontSize: 10 }} tickFormatter={(v: number) => v.toFixed(1)} />
          <YAxis stroke="#3f3f46" tick={{ fill: "#71717a", fontSize: 10 }} width={64}
            tickFormatter={(v: number) => fmtCompact(v)} />
          <Tooltip
            cursor={{ stroke: "#52525b", strokeWidth: 1 }}
            contentStyle={{ backgroundColor: "#111", border: "1px solid rgba(255,255,255,0.1)", borderRadius: 12, fontSize: 11 }}
            labelStyle={{ color: "#a1a1aa" }} itemStyle={{ color: "#fafafa" }}
            labelFormatter={(l) => `Threshold ${Number(l).toFixed(2)}`}
            formatter={(v) => [fmt(Number(v)), "Monthly result"]} />
          <ReferenceLine y={noModelValue} stroke="#71717a" strokeDasharray="4 4"
            label={{ value: "No model", position: "insideTopLeft", fill: "#a1a1aa", fontSize: 10 }} />
          <ReferenceLine x={sim.optimal.threshold ?? 0} stroke="#71717a" strokeDasharray="4 4"
            label={{ value: "Best", position: "top", fill: "#a1a1aa", fontSize: 10 }} />
          <Line type="monotone" dataKey="value" stroke="#60a5fa" strokeWidth={2} dot={false}
            activeDot={{ r: 4, fill: "#60a5fa", stroke: "#0a0a0a", strokeWidth: 2 }} isAnimationActive={false} />
          {sel && <ReferenceDot x={sel.t} y={sel.value} r={5} fill="#60a5fa" stroke="#0a0a0a" strokeWidth={2} />}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

function Notice({ tone, children }: { tone: "error" | "warn" | "ok"; children: React.ReactNode }) {
  const styles = {
    error: "bg-red-500/10 border-red-500/20 text-red-300",
    warn: "bg-amber-500/10 border-amber-500/20 text-amber-200",
    ok: "bg-emerald-500/10 border-emerald-500/20 text-emerald-300",
  }[tone];
  const Icon = tone === "ok" ? CheckCircle2 : AlertTriangle;
  return (
    <div role={tone === "error" ? "alert" : "status"} className={`p-4 rounded-xl border text-xs font-medium flex gap-3 ${styles}`}>
      <Icon className="w-4 h-4 shrink-0 mt-0.5" aria-hidden />
      <div>{children}</div>
    </div>
  );
}
