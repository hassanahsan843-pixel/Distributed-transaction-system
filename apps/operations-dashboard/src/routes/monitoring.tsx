import { useQuery } from "@tanstack/react-query";
import { api, data, type Schemas } from "@shared/api-client/index.ts";
import { formatTime } from "@shared/money/index.ts";
import { Page, Panel, Select, Status, Table, View, words } from "@shared/ui/index.tsx";
import { List } from "@shared/ui/shell.tsx";
import { Act, Id, useFilters } from "@shared/ui/staff.tsx";

export function DeadLetters() {
  const { get, set } = useFilters();
  const status = get("status") || "NEW";
  return (
    <Page title="Failed events">
      <div className="max-w-xs"><Select label="Status" value={status} onChange={(e) => set({ status: e.target.value })}>{["NEW", "REPLAYED"].map((s) => <option key={s} value={s}>{words(s)}</option>)}</Select></div>
      <List name={["dlq", status]} every={15000} empty="No failed events with this status." load={(cursor) => data(api.GET("/api/v1/ops/dlq", { params: { query: { limit: 25, status: status as "NEW", ...(cursor ? { cursor } : {}) } } }))}>
        {(rows) => <Table caption="Failed events" rows={rows} id={(d) => d.id} columns={[{ name: "Failed", cell: (d) => formatTime(d.failed_at) }, { name: "Consumer", cell: (d) => d.consumer }, { name: "Event", cell: (d) => <Id value={d.event_type ?? "unknown"} /> }, { name: "Error", cell: (d) => d.error }, { name: "Attempts", right: true, cell: (d) => d.attempts }, { name: "Status", cell: (d) => <Status value={d.status} /> },
          { name: "Action", cell: (d) => (d.replayable && d.status === "NEW" ? <Act name="Send again" title="Send this event again?" summary="Only the consumer that failed gets it. Fix the cause first." run={(reason) => data(api.POST("/api/v1/ops/dlq/{letter_id}/replay", { params: { path: { letter_id: d.id } }, body: { reason } }))} /> : "–") }]} />}
      </List>
    </Page>
  );
}

const VALUES: [Exclude<keyof Schemas["Metrics"], "as_of" | "window">, string, (value: number) => string][] = [
  ["transactions_per_second", "Completed transactions per second", (v) => v.toFixed(2)],
  ["completion_p95_seconds", "Time to complete, 95%", (v) => `${v.toFixed(2)} s`],
  ["request_p95_seconds", "Time of a request, 95%", (v) => `${Math.round(v * 1000)} ms`],
  ["error_ratio", "Requests with a server error", (v) => `${(v * 100).toFixed(2)}%`],
  ["consumer_lag", "Events waiting for consumers", (v) => v.toFixed(0)],
  ["events_waiting", "Events not yet sent to Kafka", (v) => v.toFixed(0)],
  ["database_connections_used_ratio", "Database connections used, fullest process", (v) => `${(v * 100).toFixed(0)}%`],
  ["failed_jobs_last_hour", "Failed jobs in the last hour", (v) => v.toFixed(0)],
  ["open_discrepancies", "Open discrepancies", (v) => v.toFixed(0)],
  ["backup_age_seconds", "Age of the newest backup", (v) => (v < 120 ? `${v.toFixed(0)} s` : `${(v / 60).toFixed(0)} min`)],
];

export function Monitoring() {
  const metrics = useQuery({ queryKey: ["metrics"], refetchInterval: 10_000, queryFn: () => data(api.GET("/api/v1/ops/metrics", {})) });
  const health = useQuery({ queryKey: ["health"], refetchInterval: 10_000, queryFn: () => data(api.GET("/api/v1/ops/health", {})) });
  return (
    <Page title="Monitoring">
      <View query={metrics}>{(m) => (
        <Panel title="Now">
          <dl className="grid gap-x-8 sm:grid-cols-2">{VALUES.map(([key, name, show]) => { const value = m[key]; return <div key={key} className="flex items-baseline justify-between gap-4 border-b border-rule py-3"><dt className="text-soft">{name}</dt><dd className="font-display text-2xl whitespace-nowrap tabular-nums">{value === null ? <span className="text-base text-soft">No data</span> : show(value)}</dd></div>; })}</dl>
          <p className="text-sm text-soft">Rates cover the last {m.window.replace("m", " minutes")}. Measured at {formatTime(m.as_of)}, renewed every 10 seconds.</p>
        </Panel>)}</View>
      <View query={health}>{(h) => (
        <Panel title={h.healthy ? "All processes answer" : "Some processes do not answer"}>
          <ul className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">{h.processes.map((p) => <li key={p.name} className={p.up ? "" : "font-bold text-bad"}><span aria-hidden>{p.up ? "✓ " : "✕ "}</span>{p.name}{p.up ? "" : " does not answer"}</li>)}</ul>
        </Panel>)}</View>
    </Page>
  );
}
