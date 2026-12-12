import Link from "next/link";
import CutoffDemo from "@/components/cutoff-demo";
import { buttonClass, Logo, Notice } from "@/components/ui";

const CALL = "https://calendly.com/vedantjadhav1414/30min";
const REPO = "https://github.com/VedantJadhav701/Autonomous_ML_Builder";

const STEPS = [
  { title: "Add past cases", text: "Upload a CSV, or import a table from PostgreSQL with a read-only user. One row per case, with how it turned out." },
  { title: "Fix what would mislead it", text: "Columns that give away the answer, empty fields and duplicates are flagged, with one click to leave them out." },
  { title: "Train and read the evidence", text: "Scores come from rows the model never saw, with the inputs that drive each result." },
  { title: "Set the cut-off in money", text: "Say what a good case earns and a bad one costs. Apply the cut-off and your system gets approve or flag answers." },
  { title: "Watch it in use", text: "Incoming data is compared with training data, and you can roll back to an earlier version at any time." },
];

export default function Landing() {
  return (
    <div className="bg-surface">
      <header className="border-b border-line">
        <div className="max-w-6xl mx-auto h-16 px-4 sm:px-8 flex items-center justify-between gap-3">
          <Logo />
          <nav className="flex items-center gap-1">
            <a href="#how" className={buttonClass("ghost", "sm", "max-sm:hidden")}>How it works</a>
            <a href={REPO} className={buttonClass("ghost", "sm", "max-sm:hidden")}>GitHub</a>
            <Link href="/login" className={buttonClass("ghost", "sm")}>Sign in</Link>
            <Link href="/studio" className={buttonClass("primary", "sm")}>Open studio</Link>
          </nav>
        </div>
      </header>

      <main>
        <section className="max-w-6xl mx-auto px-4 sm:px-8 py-14 lg:py-20 grid lg:grid-cols-2 gap-10 lg:gap-14 items-center">
          <div className="space-y-6">
            <h1 className="text-4xl sm:text-5xl font-semibold leading-[1.08] tracking-tight">
              Know who to approve, and what that choice is worth.
            </h1>
            <p className="text-lg text-muted max-w-xl">
              AutoStack learns from your past loans or customers, checks the model for leaks, and finds the cut-off that
              earns the most. Your team needs a spreadsheet, not a data scientist.
            </p>
            <div className="flex flex-wrap gap-3">
              <Link href="/studio" className={buttonClass("primary", "lg")}>Open studio</Link>
              <a href={CALL} className={buttonClass("secondary", "lg")}>Book a call</a>
            </div>
          </div>
          <CutoffDemo />
        </section>

        <section id="how" className="border-t border-line bg-canvas">
          <div className="max-w-6xl mx-auto px-4 sm:px-8 py-16 grid lg:grid-cols-3 gap-10">
            <h2 className="text-2xl font-semibold">From a file of past cases to decisions your system can use</h2>
            <ol className="lg:col-span-2 border-t border-line-strong">
              {STEPS.map((s, i) => (
                <li key={s.title} className="grid sm:grid-cols-[2rem_14rem_1fr] gap-x-4 gap-y-1 py-4 border-b border-line-strong">
                  <span className="text-brand font-semibold">{i + 1}</span>
                  <h3 className="font-semibold">{s.title}</h3>
                  <p className="text-sm text-muted">{s.text}</p>
                </li>
              ))}
            </ol>
          </div>
        </section>

        <section className="max-w-6xl mx-auto px-4 sm:px-8 py-16 grid lg:grid-cols-2 gap-10 items-center">
          <div className="space-y-3">
            <h2 className="text-2xl font-semibold">A model that looks perfect is usually cheating</h2>
            <p className="text-muted max-w-lg">
              A column such as “amount recovered” only exists after a borrower has defaulted. A model trained on it scores
              brilliantly in testing and fails on the next applicant. The data check catches this before training.
            </p>
          </div>
          <Notice tone="error">
            <p className="font-semibold">&lsquo;amount_recovered&rsquo; gives away the answer</p>
            <p className="text-muted">On its own it predicts &lsquo;default&rsquo; almost perfectly. Exclude it unless it is truly known when you decide.</p>
          </Notice>
        </section>

        <section className="border-t border-line bg-ink text-white">
          <div className="max-w-6xl mx-auto px-4 sm:px-8 py-16 grid lg:grid-cols-2 gap-10 items-center">
            <div className="space-y-3">
              <h2 className="text-2xl font-semibold">Ask it from your own loan system</h2>
              <p className="text-white/70 max-w-lg">
                Create a key that can only score cases for one model. Send an applicant, get back whether your policy says act or pass.
              </p>
            </div>
            <pre className="p-5 rounded-lg bg-black/30 font-mono text-[13px] overflow-x-auto">{`POST /decide
X-API-Key: ask_...

{ "data": [ { "income": 42000,
              "loan_amount": 150000,
              "credit_score": 690 } ] }`}</pre>
          </div>
        </section>
      </main>

      <footer className="border-t border-line">
        <div className="max-w-6xl mx-auto px-4 sm:px-8 py-8 flex flex-wrap items-center justify-between gap-4 text-sm text-muted">
          <Logo />
          <div className="flex gap-5">
            <a href={REPO} className="hover:text-ink">GitHub</a>
            <a href="https://linkedin.com/in/vedantjadhav-ai" className="hover:text-ink">LinkedIn</a>
            <a href={CALL} className="hover:text-ink">Book a call</a>
          </div>
        </div>
      </footer>
    </div>
  );
}
