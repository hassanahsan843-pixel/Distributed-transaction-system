import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, data, type Schemas } from "@shared/api-client/index.ts";
import { formatTime } from "@shared/money/index.ts";
import { Button, explain, Facts, Notice, Page, Panel, Select, Status, Table, words } from "@shared/ui/index.tsx";
import { List } from "@shared/ui/shell.tsx";
import { Act, Id, useFilters } from "@shared/ui/staff.tsx";

export function Reconciliation() {
  const cache = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  async function run() {
    setBusy(true); setError(undefined);
    try { await data(api.POST("/api/v1/admin/reconciliation/run", {})); await cache.invalidateQueries({ queryKey: ["runs"] }); } catch (failure) { setError(failure); } finally { setBusy(false); }
  }
  return (
    <Page title="Reconciliation" actions={<Button look="primary" busy={busy} onClick={() => void run()}>Compare all records now</Button>}>
      {error ? <Notice tone="bad">{explain(error)}</Notice> : null}
      <List name={["runs"]} every={5000} empty="No run yet." load={(cursor) => data(api.GET("/api/v1/admin/reconciliation", { params: { query: { limit: 25, ...(cursor ? { cursor } : {}) } } }))}>
        {(rows) => <Table caption="Reconciliation runs" rows={rows} id={(r) => r.id} columns={[{ name: "Started", cell: (r) => formatTime(r.started_at) }, { name: "Started by", cell: (r) => words(r.trigger) }, { name: "Result", cell: (r) => <Status value={r.status} /> }, { name: "Scope", cell: (r) => words(String((r.checks as Record<string, unknown>).scope ?? "–")) }, { name: "Discrepancies", right: true, cell: (r) => Object.values(r.checks as Record<string, unknown>).reduce<number>((sum, v) => sum + (typeof v === "number" ? v : 0), 0) }, { name: "Error", cell: (r) => r.error ?? "–" }]} />}
      </List>
    </Page>
  );
}

export function Discrepancies() {
  const { get, set } = useFilters();
  const status = get("status") || "OPEN";
  const change = (d: Schemas["Discrepancy"], to: "INVESTIGATING" | "RESOLVED" | "ACCEPTED") => (note: string) => data(api.PATCH("/api/v1/admin/reconciliation/discrepancies/{discrepancy_id}", { params: { path: { discrepancy_id: d.id }, header: { "If-Match": `"${d.version}"` } }, body: { status: to, note } }));
  return (
    <Page title="Discrepancies">
      <div className="max-w-xs"><Select label="Status" value={status} onChange={(e) => set({ status: e.target.value })}>{["OPEN", "INVESTIGATING", "RESOLVED", "ACCEPTED"].map((s) => <option key={s} value={s}>{words(s)}</option>)}</Select></div>
      <List name={["discrepancies", status]} every={15000} empty="Nothing found with this status." load={(cursor) => data(api.GET("/api/v1/admin/reconciliation/discrepancies", { params: { query: { limit: 25, status: status as "OPEN", ...(cursor ? { cursor } : {}) } } }))}>
        {(rows) => rows.map((d) => (
          <Panel key={d.id} title={words(d.type)}>
            <Facts items={[["Severity", <Status key="s" value={d.severity} />], ["Found", formatTime(d.detected_at)], ["Concerns", <Id key="e" value={d.entity_id} />], ["Expected", <Id key="x" value={JSON.stringify(d.expected)} />], ["Found instead", <Id key="a" value={JSON.stringify(d.actual)} />], ["Notes", d.notes.length ? <ul key="n">{d.notes.map((n, i) => <li key={i}>{String((n as Record<string, unknown>).note ?? (n as Record<string, unknown>).text ?? "")}</li>)}</ul> : "None"]]} />
            {(d.status === "OPEN" || d.status === "INVESTIGATING") && <div className="flex flex-wrap gap-2">
              {d.status === "OPEN" && <Act name="Investigate" title="Start to investigate?" summary="Others see that somebody works on it." run={change(d, "INVESTIGATING")} />}
              <Act name="Resolve" title="Mark as resolved?" summary="Describe the cause and the correction. The records themselves are not changed here." run={change(d, "RESOLVED")} />
              <Act name="Accept" title="Accept the difference?" summary="Say why it needs no correction." run={change(d, "ACCEPTED")} />
            </div>}
          </Panel>))}
      </List>
    </Page>
  );
}
