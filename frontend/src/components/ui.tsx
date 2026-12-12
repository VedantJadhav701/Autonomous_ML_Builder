import Link from "next/link";
import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import { AlertTriangle, CheckCircle2, Info, Loader2 } from "lucide-react";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

const buttonBase =
  "inline-flex items-center justify-center gap-2 rounded-md font-semibold transition-colors whitespace-nowrap " +
  "disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer";
const buttonVariants = {
  primary: "bg-brand text-white hover:bg-brand-strong",
  secondary: "bg-surface text-ink border border-line-strong hover:bg-canvas",
  ghost: "text-muted hover:bg-canvas hover:text-ink",
  danger: "bg-bad text-white hover:brightness-90",
};
const buttonSizes = { sm: "h-8 px-3 text-[13px]", md: "h-10 px-4 text-sm", lg: "h-11 px-5 text-[15px]" };
type Variant = keyof typeof buttonVariants;
type Size = keyof typeof buttonSizes;

export const buttonClass = (variant: Variant = "primary", size: Size = "md", className?: string) =>
  cn(buttonBase, buttonVariants[variant], buttonSizes[size], className);

export function Button({ variant = "primary", size = "md", loading = false, className, children, disabled, type = "button", ...rest }:
  React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: Size; loading?: boolean }) {
  return (
    <button type={type} disabled={disabled || loading} className={buttonClass(variant, size, className)} {...rest}>
      {loading && <Loader2 className="w-4 h-4 animate-spin" aria-hidden />}
      {children}
    </button>
  );
}

export function ButtonLink({ href, variant = "primary", size = "md", className, children }:
  { href: string; variant?: Variant; size?: Size; className?: string; children: React.ReactNode }) {
  return <Link href={href} className={buttonClass(variant, size, className)}>{children}</Link>;
}

export const inputClass =
  "w-full h-10 px-3 rounded-md bg-surface border border-line-strong text-sm text-ink placeholder:text-subtle " +
  "focus:border-brand disabled:bg-canvas";

export function Field({ label, htmlFor, hint, children }:
  { label: string; htmlFor: string; hint?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={htmlFor} className="block text-[13px] font-semibold text-ink">{label}</label>
      {children}
      {hint && <p className="text-xs text-muted">{hint}</p>}
    </div>
  );
}

export function PageHeader({ title, description, actions }:
  { title: string; description?: React.ReactNode; actions?: React.ReactNode }) {
  return (
    <header className="flex flex-wrap items-end justify-between gap-4 pb-5 border-b border-line">
      <div className="space-y-1 min-w-0">
        <h1 className="text-[22px] font-semibold leading-tight">{title}</h1>
        {description && <p className="text-sm text-muted max-w-2xl">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  );
}

export function Panel({ title, description, actions, children, className, flush = false }:
  { title?: React.ReactNode; description?: React.ReactNode; actions?: React.ReactNode; children: React.ReactNode;
    className?: string; flush?: boolean }) {
  return (
    <section className={cn("bg-surface border border-line rounded-lg", className)}>
      {(title || actions) && (
        <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-3.5 border-b border-line">
          <div>
            {title && <h2 className="text-[15px] font-semibold">{title}</h2>}
            {description && <p className="text-xs text-muted mt-0.5">{description}</p>}
          </div>
          {actions}
        </div>
      )}
      <div className={flush ? "" : "p-5"}>{children}</div>
    </section>
  );
}

const tones = {
  info: { box: "bg-surface border-line-strong text-ink", icon: "text-brand", Icon: Info },
  ok: { box: "bg-good-tint border-good/30 text-ink", icon: "text-good", Icon: CheckCircle2 },
  warn: { box: "bg-warn-tint border-warn/30 text-ink", icon: "text-warn", Icon: AlertTriangle },
  error: { box: "bg-bad-tint border-bad/30 text-ink", icon: "text-bad", Icon: AlertTriangle },
};

export function Notice({ tone = "info", children, className }:
  { tone?: keyof typeof tones; children: React.ReactNode; className?: string }) {
  const t = tones[tone];
  return (
    <div role={tone === "error" ? "alert" : "status"} className={cn("flex gap-3 p-3.5 rounded-md border text-[13px]", t.box, className)}>
      <t.Icon className={cn("w-4 h-4 shrink-0 mt-0.5", t.icon)} aria-hidden />
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}

export function Badge({ tone = "neutral", children }:
  { tone?: "neutral" | "brand" | "good" | "warn" | "bad"; children: React.ReactNode }) {
  const map = {
    neutral: "bg-canvas text-muted border-line-strong",
    brand: "bg-brand-tint text-brand-strong border-brand/25",
    good: "bg-good-tint text-good border-good/25",
    warn: "bg-warn-tint text-warn border-warn/25",
    bad: "bg-bad-tint text-bad border-bad/25",
  };
  return <span className={cn("inline-flex items-center h-5 px-1.5 rounded border text-[11px] font-semibold", map[tone])}>{children}</span>;
}

export function Stat({ label, value, sub, highlight = false }:
  { label: string; value: React.ReactNode; sub?: React.ReactNode; highlight?: boolean }) {
  return (
    <div className={cn("p-4 rounded-lg border bg-surface", highlight ? "border-brand border-2" : "border-line")}>
      <p className="text-[13px] text-muted">{label}</p>
      <p className="text-2xl font-semibold mt-1 break-words">{value}</p>
      {sub && <p className="text-xs text-subtle mt-1">{sub}</p>}
    </div>
  );
}

export function EmptyState({ icon, title, children, action }:
  { icon?: React.ReactNode; title: string; children?: React.ReactNode; action?: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center text-center px-6 py-14 rounded-lg border border-dashed border-line-strong bg-surface">
      {icon && <div className="text-brand mb-3">{icon}</div>}
      <h2 className="text-base font-semibold">{title}</h2>
      {children && <p className="text-sm text-muted mt-1 max-w-md">{children}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted">
      <Loader2 className="w-4 h-4 animate-spin" aria-hidden /> {label}
    </div>
  );
}

export const tableClass = "w-full text-sm text-left";
export const thClass = "px-4 py-2.5 text-xs font-semibold text-muted bg-canvas border-b border-line whitespace-nowrap";
export const tdClass = "px-4 py-3 border-b border-line align-middle";

export function Logo({ className }: { className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-2 font-bold text-[17px] text-ink", className)}>
      {/* The mark is the product: a row of cases split by a cut-off line. */}
      <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden>
        <rect width="22" height="22" rx="5" fill="var(--color-brand)" />
        <rect x="4" y="11" width="3" height="7" rx="1" fill="#fff" opacity=".55" />
        <rect x="8" y="8" width="3" height="10" rx="1" fill="#fff" opacity=".55" />
        <rect x="15" y="4" width="3" height="14" rx="1" fill="#fff" />
        <rect x="12.4" y="3" width="1.4" height="16" fill="#fff" />
      </svg>
      AutoStack
    </span>
  );
}

const ALGORITHMS: Record<string, string> = {
  RandomForest: "Random forest", LGBM: "LightGBM", XGB: "XGBoost", CatBoost: "CatBoost",
  LogisticRegression: "Logistic regression", Ridge: "Ridge regression",
};
/** "RandomForestClassifier" reads as "Random forest". Unknown names are shown unchanged. */
export function algorithmName(name: string | null | undefined): string {
  if (!name) return "–";
  return ALGORITHMS[name.replace(/(Classifier|Regressor)$/, "")] ?? name;
}
