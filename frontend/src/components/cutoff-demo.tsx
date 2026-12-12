"use client";

import { useState } from "react";

/* An illustrative loan book, generated with a fixed seed so everyone sees the same numbers. */
const GAIN_GOOD = 5000;      // profit on a loan that is repaid
const LOSS_DEFAULT = 50000;  // loss on a loan that defaults
const BINS = 20;

function exampleBook() {
  let seed = 11;
  const rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const normal = () => Math.sqrt(-2 * Math.log(rand())) * Math.cos(2 * Math.PI * rand());
  const repaid = new Array(BINS).fill(0), defaulted = new Array(BINS).fill(0);
  for (let i = 0; i < 1000; i++) {
    const bad = rand() < 0.12;
    const score = Math.min(0.999, Math.max(0, (bad ? 0.55 : 0.22) + normal() * (bad ? 0.18 : 0.13)));
    (bad ? defaulted : repaid)[Math.floor(score * BINS)]++;
  }
  return { repaid, defaulted };
}
const BOOK = exampleBook();
const TALLEST = Math.max(...BOOK.repaid.map((r, i) => r + BOOK.defaulted[i]));

/** Approve every applicant whose risk score is below `cut` (in bins). */
function outcome(cut: number) {
  const sum = (a: number[]) => a.slice(0, cut).reduce((x, y) => x + y, 0);
  const good = sum(BOOK.repaid), bad = sum(BOOK.defaulted);
  return { approved: good + bad, bad, result: good * GAIN_GOOD - bad * LOSS_DEFAULT };
}
const BEST = Array.from({ length: BINS + 1 }, (_, i) => i).reduce((a, b) => (outcome(b).result > outcome(a).result ? b : a));

const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", notation: "compact", maximumFractionDigits: 1 });

export default function CutoffDemo() {
  const [cut, setCut] = useState(BEST);
  const now = outcome(cut), everyone = outcome(BINS);
  return (
    <figure className="bg-surface border border-line-strong rounded-lg p-5 space-y-4">
      <figcaption className="flex items-baseline justify-between gap-3">
        <span className="text-[15px] font-semibold">Where would you draw the line?</span>
        <span className="text-xs text-subtle">Example data: 1,000 loan applications</span>
      </figcaption>

      <div>
        <div className="relative h-44 flex items-end gap-0.5" aria-hidden>
          {BOOK.repaid.map((good, i) => (
            <div key={i} className={`flex-1 h-full flex flex-col justify-end gap-px transition-opacity ${i >= cut ? "opacity-30" : ""}`}>
              <div className="bg-[#d0601f] rounded-t-sm" style={{ height: `${(BOOK.defaulted[i] / TALLEST) * 100}%` }} />
              <div className="bg-[#00897b]" style={{ height: `${(good / TALLEST) * 100}%` }} />
            </div>
          ))}
          <div className="absolute -top-1 bottom-0 w-0.5 bg-ink transition-[left] duration-150" style={{ left: `calc(${(cut / BINS) * 100}% - 1px)` }} />
        </div>
        <input type="range" min={0} max={BINS} value={cut} onChange={(e) => setCut(Number(e.target.value))}
          aria-label="Approval cut-off: approve applicants with a risk score below this"
          aria-valuetext={`Approve below ${(cut / BINS).toFixed(2)}`} className="w-full accent-ink" />
        <div className="flex justify-between text-xs text-subtle"><span>Low risk</span><span>High risk</span></div>
        <div className="flex gap-4 mt-2 text-xs text-muted">
          <span className="flex items-center gap-1.5"><span className="w-2.5 h-2.5 rounded-sm bg-[#00897b]" />Repaid</span>
          <span className="flex items-center gap-1.5"><span className="w-2.5 h-2.5 rounded-sm bg-[#d0601f]" />Defaulted</span>
          <span>Faded bars are declined</span>
        </div>
      </div>

      <dl className="grid grid-cols-3 gap-3 pt-4 border-t border-line" aria-live="polite">
        <div><dt className="text-xs text-muted">Approved</dt><dd className="text-xl font-semibold">{now.approved}</dd></div>
        <div><dt className="text-xs text-muted">Of which default</dt><dd className="text-xl font-semibold">{now.bad}</dd></div>
        <div><dt className="text-xs text-muted">Result</dt><dd className={`text-xl font-semibold ${now.result < 0 ? "text-bad" : "text-brand"}`}>{inr.format(now.result)}</dd></div>
      </dl>
      <p className="text-xs text-muted">
        Approving everyone gives {inr.format(everyone.result)}.{" "}
        {cut !== BEST && <button type="button" onClick={() => setCut(BEST)} className="font-semibold text-brand hover:underline cursor-pointer">Jump to the best cut-off</button>}
        {cut === BEST && "You are at the best cut-off for these costs."}
      </p>
    </figure>
  );
}
