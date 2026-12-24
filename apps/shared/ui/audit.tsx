import { useQuery } from "@tanstack/react-query";
import { api, data, type Schemas } from "@shared/api-client/index.ts";
import { formatTime } from "@shared/money/index.ts";
import { Page, Select, Status, Table, View } from "./index.tsx";
import { List } from "./shell.tsx";
import { Id, Search, useFilters } from "./staff.tsx";

type Page_ = { items: Schemas["AuditRecord"][]; next_cursor: string | null }; // the other form is a CSV file

export const Records = ({ rows }: { rows: Schemas["AuditRecord"][] }) => (
  <Table caption="Audit records" rows={rows} id={(r) => r.id} columns={[
    { name: "Time", cell: (r) => formatTime(r.occurred_at) }, { name: "Action", cell: (r) => <Id value={r.action} /> }, { name: "Outcome", cell: (r) => <Status value={r.outcome} /> },
    { name: "Who", cell: (r) => <Id value={r.actor_id ?? r.actor_type.toLowerCase()} /> }, { name: "On what", cell: (r) => <Id value={r.target_id} /> }, { name: "Reason", cell: (r) => r.reason ?? "–" }, { name: "Correlation", cell: (r) => <Id value={r.correlation_id} /> }]} />
);

export function TransactionAudit({ id }: { id: string }) {
  const query = useQuery({ queryKey: ["audit", id], queryFn: () => data(api.GET("/api/v1/audit/transactions/{transaction_id}", { params: { path: { transaction_id: id } } })) });
  return <View query={query} isEmpty={(d) => d.items.length === 0} empty="No audit records yet.">{(d) => <Records rows={d.items} />}</View>;
}

export function Audit() {
  const { get, set } = useFilters();
  const names = ["target_id", "actor_id", "action", "correlation_id"] as const;
  const labels = { target_id: "Changed item (ID)", actor_id: "Person (user ID)", action: "Action, such as account.suspended", correlation_id: "Correlation ID" };
  const filters = Object.fromEntries([...names, "outcome"].map((n) => [n, get(n)]).filter(([, v]) => v));
  return (
    <Page title="Audit log">
      <div className="grid gap-4 md:grid-cols-2">{names.map((n) => <Search key={n} name={n} label={labels[n]} />)}
        <Select label="Outcome" value={get("outcome")} onChange={(e) => set({ outcome: e.target.value })}><option value="">All</option><option value="SUCCESS">Success</option><option value="DENIED">Denied</option><option value="FAILURE">Failure</option></Select></div>
      <List name={["audit", filters]} empty="No records match." load={(cursor) => data(api.GET("/api/v1/audit", { params: { query: { limit: 50, ...filters, ...(cursor ? { cursor } : {}) } } })) as Promise<Page_>}>{(rows) => <Records rows={rows} />}</List>
    </Page>
  );
}
