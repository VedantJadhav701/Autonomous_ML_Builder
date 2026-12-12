"use client";

import React, { useEffect, useMemo, useState } from "react";
import { Scale, Info, Copy, Check } from "lucide-react";
import { Button, ButtonLink, EmptyState, Field, inputClass, Loading, Notice, PageHeader, Panel, Stat } from "@/components/ui";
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
        <EmptyState icon={<Scale className="w-7 h-7" />} title="No model yet"
          action={<ButtonLink href="/studio/train">Train a model</ButtonLink>}>
          Train a yes/no model first, such as loan default or churn. Then price every decision here.
        </EmptyState>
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
        <EmptyState icon={<Info className="w-7 h-7" />} title="Decision simulator unavailable">{reason}</EmptyState>
      </Shell>
    );
  }

  return (
    <Shell>
      <div className="grid xl:grid-cols-3 gap-6 items-start">
        <Panel title="Your costs">
          <div className="space-y-5">
            <Field label="Outcome you want to catch" htmlFor="event"
              hint={<>Cases flagged as likely <b className="text-ink">&quot;{eventClass}&quot;</b> get your action, such as reject, call or block.</>}>
              <select id="event" value={eventClass} onChange={e => setEventChoice(e.target.value)} className={inputClass}>
                {labels.map(l => <option key={l} value={l}>{results.target_col ?? "Target"} = {l}</option>)}
              </select>
            </Field>

            <div className="space-y-1.5">
              <p className="text-[13px] font-semibold">Start from a template</p>
              <div className="flex flex-wrap gap-2">
                {PRESETS.map(p => (
                  <Button key={p.name} variant="secondary" size="sm" title={p.hint} onClick={() => setInputs(p.values)}>{p.name}</Button>
                ))}
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3 items-end">
              {FIELDS.map(f => (
                <MoneyField key={f.key} id={f.key} label={f.label} help={f.help} value={inputs[f.key]}
                  onChange={v => setInputs(prev => ({ ...prev, [f.key]: v }))} />
              ))}
              <MoneyField id="volume" label="Cases per month" help="How many cases you decide on each month."
                value={inputs.volume} onChange={v => setInputs(prev => ({ ...prev, volume: v }))} />
              <Field label="Currency" htmlFor="currency">
                <select id="currency" value={currency} onChange={e => setCurrency(e.target.value as Currency)} className={inputClass}>
                  {(Object.keys(CURRENCIES) as Currency[]).map(c => <option key={c} value={c}>{CURRENCIES[c].label}</option>)}
                </select>
              </Field>
            </div>

            {inputError && <Notice tone="error">{inputError}</Notice>}
          </div>
        </Panel>

        <div className="xl:col-span-2 space-y-5 min-w-0">
          {currentError && <Notice tone="error">{currentError}</Notice>}
          {loading && !inputError && <Loading label="Pricing every cut-off on held-out data…" />}

          {current && selected && noModel && (
            <>
              <div className="grid md:grid-cols-3 gap-4">
                <Stat label="Monthly gain vs. no model" value={money.signed(current.uplift_per_period)}
                  sub={`Best case: cut-off chosen and scored on the same cases, vs. "${current.best_no_model_policy === "act_on_none" ? "flag nobody" : "flag everyone"}"`}
                  highlight={current.validated_uplift_per_period === null} />
                <Stat label="Validated monthly gain"
                  value={current.validated_uplift_per_period === null ? "–" : money.signed(current.validated_uplift_per_period)}
                  sub="Realistic: cut-off picked on one half of the test data, scored on the other half"
                  highlight={current.validated_uplift_per_period !== null} />
                <Stat label="Monthly result at the best cut-off" value={money.f(current.optimal.value_per_period)}
                  sub={`Cut-off ${current.optimal.threshold?.toFixed(2)}, flags ${pct(current.optimal.flagged_rate)} of cases`} />
              </div>

              <Panel title="Monthly result by cut-off"
                description={`Based on ${current.n_holdout} held-out cases (${current.n_events} were "${eventClass}") the model never saw in training.`}>
                <div className="space-y-4">
                  <ValueChart sim={current} selectedIdx={selectedIdx} noModelValue={noModel.value_per_period}
                    fmt={money.f} fmtCompact={money.compact} />

                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between">
                      <label htmlFor="threshold" className="text-[13px] font-semibold">
                        Flag when probability is at least {selected.threshold?.toFixed(2)}
                      </label>
                      {selectedIdx !== optimalIdx && (
                        <button type="button" onClick={() => requestKey && setSelection({ key: requestKey, idx: optimalIdx })}
                          className="text-xs font-semibold text-brand hover:underline cursor-pointer">Reset to best</button>
                      )}
                    </div>
                    <input id="threshold" type="range" min={0} max={current.curve.length - 1} step={1} value={selectedIdx}
                      onChange={e => requestKey && setSelection({ key: requestKey, idx: Number(e.target.value) })}
                      className="w-full accent-brand" />
                  </div>

                  <dl className="grid grid-cols-2 md:grid-cols-4 gap-px bg-line border border-line rounded-md overflow-hidden">
                    <MiniStat label="Monthly result" value={money.f(selected.value_per_period)} />
                    <MiniStat label="Vs. no model" value={money.signed(selected.value_per_period - noModel.value_per_period)} />
                    <MiniStat label="Cases flagged" value={pct(selected.flagged_rate)} />
                    <MiniStat label={`"${eventClass}" caught`} value={pct(selected.recall)} />
                  </dl>
                  <OutcomeTable p={selected} volume={values?.volume ?? 0} n={current.n_holdout} eventClass={eventClass} />
                </div>
              </Panel>

              {current.warnings.length > 0 && (
                <Notice tone="warn">
                  <ul className="space-y-1">{current.warnings.map(w => <li key={w}>{w}</li>)}</ul>
                </Notice>
              )}

              <Panel title="Make this the live decision policy"
                description={`The /decide API will return act or pass for each case at cut-off ${selected.threshold?.toFixed(2)}.`}
                actions={
                  <Button onClick={applyPolicy} loading={applyState?.status === "saving"} disabled={!!inputError}>Apply policy</Button>
                }>
                <div className="space-y-3">
                  {!applyState && <p className="text-sm text-muted">Nothing changes until you apply it.</p>}
                  {applyState?.status === "done" && (
                    <>
                      <Notice tone="ok">{applyState.message}</Notice>
                      <div className="relative">
                        <pre className="p-3.5 pr-12 rounded-md bg-ink text-white/90 font-mono text-xs overflow-x-auto">{curlExample}</pre>
                        <button type="button" aria-label="Copy example request"
                          onClick={() => { navigator.clipboard.writeText(curlExample).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }, () => undefined); }}
                          className="absolute top-2 right-2 p-2 rounded bg-white/10 text-white hover:bg-white/20 cursor-pointer">
                          {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                        </button>
                      </div>
                    </>
                  )}
                  {applyState?.status === "error" && <Notice tone="error">{applyState.message}</Notice>}
                </div>
              </Panel>
            </>
          )}
        </div>
      </div>
    </Shell>
  );
}

// ── Sub-components ───────────────────────────────────────────────────────────

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <>
      <PageHeader title="Decisions" description="Turn model scores into the policy that makes the most money, then make it live." />
      {children}
    </>
  );
}

function MoneyField({ id, label, help, value, onChange }:
  { id: string; label: string; help: string; value: string; onChange: (v: string) => void }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} title={help} className="block text-[13px] font-semibold">{label}</label>
      <input id={id} type="number" inputMode="decimal" min={0} step="any" value={value} title={help}
        onChange={e => onChange(e.target.value)} className={inputClass} />
    </div>
  );
}

function MiniStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="p-3 bg-surface">
      <dt className="text-xs text-muted truncate">{label}</dt>
      <dd className="text-[15px] font-semibold">{value}</dd>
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
    <table className="w-full text-[13px]">
      <caption className="sr-only">Expected outcomes per month at the selected cut-off</caption>
      <thead>
        <tr className="text-muted text-left">
          <th className="font-semibold py-1">Outcome</th>
          <th className="font-semibold py-1 text-right">Per month (est.)</th>
          <th className="font-semibold py-1 text-right">In test data</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(([name, c]) => (
          <tr key={name} className="border-t border-line">
            <td className="py-1.5">{name}</td>
            <td className="py-1.5 text-right font-semibold">{scale(c)}</td>
            <td className="py-1.5 text-right text-muted">{c}</td>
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
  const axis = { fill: "#52616d", fontSize: 11 };
  return (
    <div className="h-64 w-full" role="img"
      aria-label={`Monthly result by cut-off. Best cut-off ${sim.optimal.threshold?.toFixed(2)} gives ${fmt(sim.optimal.value_per_period)}.`}>
      <ResponsiveContainer>
        <LineChart data={data} margin={{ top: 16, right: 16, bottom: 8, left: 8 }}>
          <CartesianGrid stroke="#e8ecef" vertical={false} />
          <XAxis dataKey="t" type="number" domain={[0, 1]} ticks={[0, 0.2, 0.4, 0.6, 0.8, 1]}
            stroke="#c3ccd3" tick={axis} tickFormatter={(v: number) => v.toFixed(1)} />
          <YAxis stroke="#c3ccd3" tick={axis} width={68} tickFormatter={(v: number) => fmtCompact(v)} />
          <Tooltip cursor={{ stroke: "#6a7782", strokeWidth: 1 }}
            contentStyle={{ background: "#fff", border: "1px solid #c3ccd3", borderRadius: 6, fontSize: 12 }}
            labelFormatter={(l) => `Cut-off ${Number(l).toFixed(2)}`}
            formatter={(v) => [fmt(Number(v)), "Monthly result"]} />
          <ReferenceLine y={noModelValue} stroke="#6a7782" strokeDasharray="4 4"
            label={{ value: "No model", position: "insideTopLeft", ...axis }} />
          <ReferenceLine x={sim.optimal.threshold ?? 0} stroke="#6a7782" strokeDasharray="4 4"
            label={{ value: "Best", position: "top", ...axis }} />
          <Line type="monotone" dataKey="value" stroke="#0b5c63" strokeWidth={2} dot={false}
            activeDot={{ r: 4, fill: "#0b5c63", stroke: "#fff", strokeWidth: 2 }} isAnimationActive={false} />
          {sel && <ReferenceDot x={sel.t} y={sel.value} r={5} fill="#0b5c63" stroke="#fff" strokeWidth={2} />}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
