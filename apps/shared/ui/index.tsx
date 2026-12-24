import { type ButtonHTMLAttributes, type FormEvent, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes, useEffect, useId, useRef, useState } from "react";
import { ApiError } from "@shared/api-client/index.ts";
import { formatMoney, formatTime } from "@shared/money/index.ts";

const box = "min-h-11 w-full rounded-md border border-edge bg-sheet px-3 text-base text-ink aria-invalid:border-bad";
const looks = {
  primary: "bg-accent text-on-accent border-accent",
  plain: "bg-sheet text-ink border-edge",
  danger: "bg-sheet text-bad border-bad",
};

export function Button({ look = "plain", busy = false, children, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { look?: keyof typeof looks; busy?: boolean }) {
  // `aria-disabled` keeps the focus where it is while the request runs. The handler ignores further clicks
  return (
    <button type="button" {...rest} aria-disabled={busy || undefined} onClick={busy ? (e) => e.preventDefault() : rest.onClick}
      className={`inline-flex min-h-11 items-center justify-center rounded-md border px-4 font-medium whitespace-nowrap hover:underline disabled:opacity-55 aria-disabled:opacity-55 ${looks[look]}`}>
      {busy ? "Please wait…" : children}
    </button>
  );
}

type Labelled = { label: string; hint?: string; error?: string | undefined };

function Labels({ id, label, hint, error, children }: Labelled & { id: string; children: ReactNode }) {
  return (
    <div className="grid gap-1.5">
      <label htmlFor={id} className="font-medium">{label}</label>
      {hint && <p id={`${id}-hint`} className="text-sm text-soft">{hint}</p>}
      {children}
      {error && <p id={`${id}-error`} className="text-sm text-bad">{error}</p>}
    </div>
  );
}
const described = (id: string, { hint, error }: Labelled) => [hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(" ") || undefined;

export function Input({ label, hint, error, ...rest }: Labelled & InputHTMLAttributes<HTMLInputElement>) {
  const id = useId();
  const labels = { label, ...(hint ? { hint } : {}), error };
  return (
    <Labels id={id} {...labels}>
      <input id={id} {...rest} aria-invalid={error ? true : undefined} aria-describedby={described(id, labels)} className={box} />
    </Labels>
  );
}

export function Select({ label, hint, error, children, ...rest }: Labelled & SelectHTMLAttributes<HTMLSelectElement>) {
  const id = useId();
  const labels = { label, ...(hint ? { hint } : {}), error };
  return (
    <Labels id={id} {...labels}>
      <select id={id} {...rest} aria-invalid={error ? true : undefined} aria-describedby={described(id, labels)} className={box}>{children}</select>
    </Labels>
  );
}

export function Page({ title, actions, children }: { title: string; actions?: ReactNode; children: ReactNode }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    document.title = `${title} · DTPS`;
    heading.current?.focus(); // people who use a screen reader hear that the page changed
  }, [title]);
  return (
    <div className="grid gap-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 ref={heading} tabIndex={-1} className="text-3xl outline-none">{title}</h1>
        {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
      </header>
      {children}
    </div>
  );
}

export function Panel({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <section className="grid min-w-0 content-start gap-4 rounded-lg border border-rule bg-sheet p-5">
      {title && <h2 className="text-xl">{title}</h2>}
      {children}
    </section>
  );
}

export function Notice({ tone = "info", children }: { tone?: "info" | "good" | "bad"; children: ReactNode }) {
  const colour = { info: "border-edge", good: "border-good", bad: "border-bad" }[tone];
  return <div role={tone === "bad" ? "alert" : "status"} className={`rounded-md border-2 bg-sheet px-4 py-3 ${colour}`}>{children}</div>;
}

export function Money({ value, currency = "USD", large = false }: { value: string; currency?: string; large?: boolean }) {
  return <span className={`tabular-nums whitespace-nowrap ${large ? "font-display text-4xl" : ""}`}>{formatMoney(value, currency)}</span>;
}

/** The text says what the state is. Mark and colour only help to find it. */
export function Status({ value }: { value: string }) {
  const good = ["COMPLETED", "ACTIVE", "APPROVED", "PASSED", "RESOLVED", "READY", "SUCCESS", "REPLAYED"];
  const bad = ["REJECTED", "FAILED", "SUSPENDED", "DISCREPANCIES", "CRITICAL", "DENIED", "FAILURE", "HIGH"];
  const still = ["CANCELLED", "EXPIRED", "CLOSED", "REVERSED", "ACCEPTED"];
  const [mark, colour] = good.includes(value) ? ["✓", "text-good"] : bad.includes(value) ? ["✕", "text-bad"] : still.includes(value) ? ["–", "text-soft"] : ["…", "text-warn"];
  return <span className={`inline-flex gap-1.5 font-medium whitespace-nowrap ${colour}`}><span aria-hidden>{mark}</span>{words(value)}</span>;
}

/** The way of a transaction. Only the last state is the present one. */
export function Progress({ steps }: { steps: { status?: unknown; changed_at?: unknown }[] }) {
  return (
    <ol className="grid gap-2">
      {steps.map((step, i) => (
        <li key={i} className="flex flex-wrap justify-between gap-3">
          {i === steps.length - 1 ? <Status value={String(step.status)} /> : <span className="inline-flex gap-1.5"><span aria-hidden>✓</span>{words(String(step.status))}</span>}
          <span className="text-soft">{formatTime(String(step.changed_at))}</span>
        </li>
      ))}
    </ol>
  );
}

export function words(code: string): string {
  const text = code.replaceAll("_", " ").toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function Facts({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_1fr]">
      {items.map(([name, value]) => <div key={name} className="contents"><dt className="text-soft">{name}</dt><dd className="min-w-0 break-words">{value}</dd></div>)}
    </dl>
  );
}

export type Column<T> = { name: string; right?: boolean; cell: (row: T) => ReactNode };
export function Table<T>({ caption, rows, columns, id }: { caption: string; rows: T[]; columns: Column<T>[]; id: (row: T) => string }) {
  return (
    // Wide tables scroll inside this box, also with the keyboard
    <div className="overflow-x-auto rounded-lg border border-rule bg-sheet" tabIndex={0} role="region" aria-label={caption}>
      <table className="w-full border-collapse text-left">
        <caption className="sr-only">{caption}</caption>
        <thead><tr className="border-b-2 border-rule">{columns.map((c) => <th key={c.name} scope="col" className={`px-4 py-3 text-sm font-medium text-soft ${c.right ? "text-right" : ""}`}>{c.name}</th>)}</tr></thead>
        <tbody>{rows.map((row) => <tr key={id(row)} className="border-b border-rule last:border-0">{columns.map((c) => <td key={c.name} className={`px-4 py-3 align-top ${c.right ? "text-right" : ""}`}>{c.cell(row)}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
}

export function explain(error: unknown): string {
  if (!(error instanceof ApiError)) return "Something went wrong. Reload the page.";
  if (error.status === 403) return "Your role does not allow this.";
  if (error.unclear) return "The service cannot answer at the moment. Try again shortly.";
  return error.message;
}

type Query<T> = { data: T | undefined; error: unknown; isPending: boolean; isFetching: boolean; refetch: () => unknown };

/** One place for loading, no permission, error, stale and empty, so that no view forgets one of them. */
export function View<T>({ query, empty, isEmpty, children }: { query: Query<T>; empty?: ReactNode; isEmpty?: (data: T) => boolean; children: (data: T) => ReactNode }) {
  const retry = <Button onClick={() => void query.refetch()} busy={query.isFetching}>Try again</Button>;
  if (query.data === undefined) {
    if (query.isPending) return <p role="status" className="py-8 text-soft">Loading…</p>;
    const lasting = query.error instanceof ApiError && !query.error.unclear;
    return <Notice tone="bad"><div className="flex flex-wrap items-center justify-between gap-3"><span>{explain(query.error)}</span>{!lasting && retry}</div></Notice>;
  }
  return (
    <>
      {query.error ? <Notice><div className="flex flex-wrap items-center justify-between gap-3"><span>This may be out of date. {explain(query.error)}</span>{retry}</div></Notice> : null}
      {isEmpty?.(query.data) ? <p className="rounded-lg border border-dashed border-edge px-5 py-8 text-soft">{empty ?? "Nothing here yet."}</p> : children(query.data)}
    </>
  );
}

/** Asks for a reason before an action that others will look at. */
export function ReasonDialog({ open, title, summary, action, danger = false, onClose, onConfirm }: { open: boolean; title: string; summary: ReactNode; action: string; danger?: boolean; onClose: () => void; onConfirm: (reason: string) => Promise<unknown> }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const name = useId();
  useEffect(() => {
    if (open) { setError(undefined); dialog.current?.showModal(); } else dialog.current?.close();
  }, [open]);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const reason = String(new FormData(event.currentTarget).get("reason")).trim();
    if (reason.length < 3) return setError("Write at least 3 characters.");
    setBusy(true);
    try { await onConfirm(reason); onClose(); } catch (failure) { setError(explain(failure)); } finally { setBusy(false); }
  }
  return (
    <dialog ref={dialog} aria-labelledby={name} onClose={onClose} className="m-auto w-[min(32rem,calc(100vw-2rem))] rounded-lg border border-rule bg-sheet p-6 text-ink">
      {open && (
        <form onSubmit={(e) => void submit(e)} className="grid gap-4" noValidate>
          <h2 id={name} className="text-2xl">{title}</h2>
          <div>{summary}</div>
          <Input label="Reason" hint="It is kept in the audit log." name="reason" maxLength={500} autoComplete="off" error={error} />
          <div className="flex flex-wrap justify-end gap-2"><Button onClick={onClose}>Go back</Button><Button type="submit" look={danger ? "danger" : "primary"} busy={busy}>{action}</Button></div>
        </form>
      )}
    </dialog>
  );
}
