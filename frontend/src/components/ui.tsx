import { CircleAlert, CircleCheck, CircleDashed, CircleMinus, Loader2, TriangleAlert, type LucideIcon } from "lucide-react";
import { useId, type ButtonHTMLAttributes, type ReactNode } from "react";

export function Card({ title, note, actions, children }: {
  title?: string;
  note?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}) {
  const id = useId();
  return (
    <section className="min-w-0 rounded-lg border border-line bg-surface p-4" aria-labelledby={title ? id : undefined}>
      {title && (
        <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0">
            <h2 id={id} className="text-sm font-semibold">{title}</h2>
            {note && <p className="mt-0.5 text-xs text-muted">{note}</p>}
          </div>
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}

export function Stat({ label, value, note }: { label: string; value: ReactNode; note?: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-line bg-surface px-4 py-3">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="mt-1 text-2xl font-semibold break-words">{value}</dd>
      {note && <dd className="mt-0.5 text-xs text-muted">{note}</dd>}
    </div>
  );
}

export const StatGrid = ({ children }: { children: ReactNode }) => (
  <dl className="grid grid-cols-2 gap-3 lg:grid-cols-4">{children}</dl>
);

export type Tone = "good" | "warning" | "critical" | "neutral";

const TONES: Record<Tone, [LucideIcon, string]> = {
  good: [CircleCheck, "text-good"],
  warning: [TriangleAlert, "text-warning"],
  critical: [CircleAlert, "text-critical"],
  neutral: [CircleMinus, "text-muted"],
};

/** Always an icon and a word, so the state never depends on color. */
export function Status({ tone, children }: { tone: Tone; children: ReactNode }) {
  const [Icon, color] = TONES[tone];
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
      <Icon aria-hidden className={`size-4 shrink-0 ${color}`} />
      {children}
    </span>
  );
}

export function Button({ variant = "secondary", className = "", ...props }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "danger" }) {
  const style = {
    primary: "border-transparent bg-accent text-accent-ink font-medium hover:opacity-90",
    secondary: "border-line bg-surface text-ink hover:bg-raised",
    danger: "border-critical text-ink hover:bg-raised",
  }[variant];
  return (
    <button
      type="button"
      className={`inline-flex items-center justify-center gap-1.5 rounded-md border px-3 py-1.5 text-sm disabled:cursor-not-allowed disabled:opacity-50 ${style} ${className}`}
      {...props}
    />
  );
}

export function Field({ label, hint, error, children }: {
  label: string;
  hint?: string;
  error?: string | null;
  children: ReactNode;
}) {
  return (
    <label className="block min-w-0 text-sm">
      <span className="mb-1 block font-medium">{label}</span>
      {children}
      {error ? <span role="alert" className="mt-1 block text-xs text-critical">{error}</span>
        : hint && <span className="mt-1 block text-xs text-muted">{hint}</span>}
    </label>
  );
}

export function Table({ caption, head, children }: { caption: string; head: string[]; children: ReactNode }) {
  return (
    // Wide tables scroll on their own, so the page never scrolls sideways.
    <div className="overflow-x-auto" tabIndex={0} role="region" aria-label={caption}>
      <table className="w-full text-left text-sm [&_td]:border-t [&_td]:border-line [&_td]:px-2 [&_td]:py-2 [&_th]:px-2 [&_th]:py-1.5">
        <caption className="sr-only">{caption}</caption>
        <thead className="text-xs text-muted">
          <tr>{head.map((label) => <th key={label} scope="col" className="font-medium whitespace-nowrap">{label}</th>)}</tr>
        </thead>
        <tbody className="tabular-nums">{children}</tbody>
      </table>
    </div>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <p role="status" className="flex items-center gap-2 py-8 text-sm text-muted">
      <Loader2 aria-hidden className="size-4 motion-safe:animate-spin" />
      {label}…
    </p>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-line px-4 py-8 text-center">
      <CircleDashed aria-hidden className="mx-auto size-6 text-muted" />
      <p className="mt-2 text-sm font-medium">{title}</p>
      {children && <div className="mx-auto mt-1 max-w-prose text-sm text-muted">{children}</div>}
    </div>
  );
}

export function ErrorNote({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div role="alert" className="rounded-lg border border-critical bg-surface px-4 py-3 text-sm">
      <p className="font-medium"><Status tone="critical">{title}</Status></p>
      {children && <div className="mt-1 text-muted">{children}</div>}
    </div>
  );
}
