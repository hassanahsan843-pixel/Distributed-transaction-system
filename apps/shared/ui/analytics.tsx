import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, data, type Schemas } from "@shared/api-client/index.ts";
import { formatMoney, formatTime } from "@shared/money/index.ts";
import { Notice, Page, Panel, Select, Table, View, words } from "./index.tsx";
import { useFilters } from "./staff.tsx";

type Point = Schemas["AnalyticsSeries"]["points"][number];
const RANGES = {
  hour: { name: "Last hour, by minute", step: "minute", minutes: 60 },
  day: { name: "Last 24 hours, by hour", step: "hour", minutes: 24 * 60 },
  month: { name: "Last 30 days, by day", step: "day", minutes: 30 * 24 * 60 },
} as const;
const seconds = (ms: number) => `${(ms / 1000).toFixed(ms < 9950 ? 2 : 0)} s`;
const whole = (n: number) => n.toLocaleString("en-US");
const share = (part: number, all: number) => (all ? `${((part / all) * 100).toFixed(1)}%` : "–");

/** The next round number, so that the axis ends at a value that people can read. */
export function ceiling(value: number): number {
  if (value <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  return ([1, 2, 5, 10].find((n) => n * power >= value) ?? 10) * power;
}

/** One measure over time. A missing value leaves a gap, which is different from zero. All values are also in the table. */
export function Bars({ title, points, value, show }: { title: string; points: Point[]; value: (p: Point) => number | null; show: (n: number) => string }) {
  const [at, setAt] = useState<number>();
  const values = points.map(value);
  const top = ceiling(Math.max(0, ...values.map((v) => v ?? 0)));
  const focus = at === undefined ? undefined : points[at];
  const reading = at === undefined ? null : (values[at] ?? null);
  const peak = values.reduce<number>((best, v, i) => ((v ?? -1) > (values[best] ?? -1) ? i : best), 0);
  const highest = values[peak];
  return (
    <Panel title={title}>
      <p className="min-h-12 text-sm text-soft sm:min-h-6" aria-hidden>
        {focus ? <><strong className="text-base text-ink tabular-nums">{reading === null ? "No data" : show(reading)}</strong> at {formatTime(focus.at)}</> : "Point at a bar to read it"}
      </p>
      <div className="grid grid-cols-[1fr_max-content] gap-x-2" role="img" aria-label={`${title}. ${highest == null ? "No data in this period." : `Highest: ${show(highest)} at ${formatTime(points[peak]?.at ?? "")}.`} All values are in the table below.`}>
        <div className={`relative flex h-36 items-end border-b border-edge ${points.length > 31 ? "gap-px" : "gap-0.5"}`} onPointerLeave={() => setAt(undefined)}>
          <span className="pointer-events-none absolute inset-x-0 top-0 border-t border-rule" /><span className="pointer-events-none absolute inset-x-0 top-1/2 border-t border-rule" />
          {values.map((v, i) => (
            <span key={points[i]?.at} className="relative flex h-full min-w-0 flex-1 items-end" onPointerEnter={() => setAt(i)} onPointerDown={() => setAt(i)}>
              <span className={`w-full rounded-t-sm forced-colors:bg-[CanvasText] ${at === undefined || at === i ? "bg-accent" : "bg-accent/50"}`} style={{ height: `${((v ?? 0) / top) * 100}%`, minHeight: v ? 2 : 0 }} />
            </span>
          ))}
        </div>
        <div className="flex h-36 flex-col justify-between text-right text-xs text-soft tabular-nums"><span>{show(top)}</span><span>{show(top / 2)}</span><span>{show(0)}</span></div>
        <div className="flex justify-between pt-1 text-xs text-soft"><span>{formatTime(points[0]?.at ?? "")}</span><span>{formatTime(points.at(-1)?.at ?? "")}</span></div>
      </div>
    </Panel>
  );
}

function Tile({ name, value }: { name: string; value: string }) {
  return <div className="flex items-baseline justify-between gap-4 border-b border-rule py-3"><dt className="text-soft">{name}</dt><dd className="font-display text-2xl whitespace-nowrap tabular-nums">{value}</dd></div>;
}

function Quality({ found }: { found: Schemas["DataQuality"] }) {
  if (found.status !== "SUSPECT") return null;
  return <Notice tone="bad">These numbers can be wrong. A check of the data found: {Object.entries(found.problems).map(([name, n]) => `${words(name).toLowerCase()} (${whole(n)})`).join(", ")}. The records of the ledger are not affected.</Notice>;
}

export function Analytics() {
  const { get, set } = useFilters();
  const key = (get("range") in RANGES ? get("range") : "day") as keyof typeof RANGES;
  const { step, minutes } = RANGES[key];
  const query = useQuery({
    queryKey: ["analytics", key], refetchInterval: 15_000,
    queryFn: async () => {
      const start = new Date(Date.now() - minutes * 60_000).toISOString();
      const [summary, series] = await Promise.all([data(api.GET("/api/v1/analytics/summary", { params: { query: { start } } })), data(api.GET("/api/v1/analytics/timeseries", { params: { query: { start, step } } }))]);
      return { summary, series };
    },
  });
  return (
    <Page title="Analytics">
      <div className="max-w-xs"><Select label="Period" value={key} onChange={(e) => set({ range: e.target.value })}>{Object.entries(RANGES).map(([id, r]) => <option key={id} value={id}>{r.name}</option>)}</Select></div>
      <View query={query}>{({ summary: s, series }) => {
        const usd = s.volumes.find((v) => v.currency === "USD");
        const decided = s.risk_decisions.approve + s.risk_decisions.review + s.risk_decisions.reject;
        return (
          <>
            <Quality found={s.quality} />
            <Panel title="In this period">
              <dl className="grid gap-x-8 sm:grid-cols-2">
                <Tile name="Transactions" value={whole(usd?.created ?? 0)} />
                <Tile name="Completed value" value={formatMoney(usd?.completed_value ?? "0.00", "USD")} />
                <Tile name="Average value" value={usd?.average_value ? formatMoney(usd.average_value, "USD") : "–"} />
                <Tile name="Refused" value={share(usd?.rejected ?? 0, usd?.created ?? 0)} />
                <Tile name="Technical failures" value={s.failure_ratio === null ? "–" : `${(s.failure_ratio * 100).toFixed(2)}%`} />
                <Tile name="Time to complete, 95%" value={s.latency_p95_ms === null ? "–" : seconds(s.latency_p95_ms)} />
                <Tile name="Active accounts" value={whole(s.active_accounts)} />
                <Tile name="Sent to risk review" value={share(s.risk_decisions.review, decided)} />
                <Tile name="New discrepancies" value={whole(s.discrepancies)} />
              </dl>
              <p className="text-sm text-soft">{s.data_as_of ? `Newest transaction: ${formatTime(s.data_as_of)}.` : "There are no transactions yet."} A transaction counts at the time when it was created. {s.quality.status === "OK" && s.quality.checked_at ? `The data was last checked at ${formatTime(s.quality.checked_at)}.` : ""}</p>
            </Panel>
            <div className="grid gap-6 lg:grid-cols-2">
              <Bars title={`Transactions per ${step}`} points={series.points} value={(p) => p.created} show={(n) => whole(n)} />
              <Bars title={`Completed value per ${step}`} points={series.points} value={(p) => Number(p.completed_value)} show={(n) => `$${n.toLocaleString("en-US", { maximumFractionDigits: n < 10 ? 2 : 0 })}`} />
              <Bars title="Time to complete, 95%" points={series.points} value={(p) => p.latency_p95_ms} show={seconds} />
              <Bars title={`Refused or failed per ${step}`} points={series.points} value={(p) => p.rejected + p.failed} show={(n) => whole(n)} />
            </div>
            <details className="min-w-0"><summary className="cursor-pointer py-2 font-medium">All values as a table</summary>
              <Table caption="Transactions over time" rows={[...series.points].reverse()} id={(p) => p.at} columns={[{ name: "From", cell: (p) => formatTime(p.at) }, { name: "Created", right: true, cell: (p) => whole(p.created) }, { name: "Completed", right: true, cell: (p) => whole(p.completed) }, { name: "Refused", right: true, cell: (p) => whole(p.rejected) }, { name: "Failed", right: true, cell: (p) => whole(p.failed) }, { name: "Completed value", right: true, cell: (p) => formatMoney(p.completed_value, "USD") }, { name: "Time to complete, 95%", right: true, cell: (p) => (p.latency_p95_ms === null ? "–" : seconds(p.latency_p95_ms)) }]} />
            </details>
          </>
        );
      }}</View>
    </Page>
  );
}
