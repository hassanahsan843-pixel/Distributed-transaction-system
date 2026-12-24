import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";
import { api, data } from "@shared/api-client/index.ts";
import { formatTime } from "@shared/money/index.ts";
import { Facts, Money, Page, Panel, Select, Status, Table, View, words } from "@shared/ui/index.tsx";
import { List } from "@shared/ui/shell.tsx";
import { Act, Id, useFilters } from "@shared/ui/staff.tsx";

type Row = Record<string, unknown>;
const text = (value: unknown) => (value === null || value === undefined ? "–" : typeof value === "object" ? JSON.stringify(value) : String(value));
const shown = (name: string, value: unknown) => (/amount|sent_|received_|average/.test(name) && /^-?\d+(\.\d+)?$/.test(String(value)) ? <Money value={String(value)} /> : /_at$/.test(name) && value ? formatTime(String(value)) : /_id$/.test(name) ? <Id value={text(value)} /> : text(value));
const all = (row: Row | null | undefined) => Object.entries(row ?? {}).map(([k, v]): [string, React.ReactNode] => [words(k), shown(k, v)]);

export function Reviews() {
  const { get, set } = useFilters();
  const status = get("status") || "OPEN";
  return (
    <Page title="Risk reviews">
      <div className="max-w-xs"><Select label="Status" value={status} onChange={(e) => set({ status: e.target.value })}>{["OPEN", "ESCALATED", "APPROVED", "REJECTED", "CLOSED"].map((s) => <option key={s} value={s}>{words(s)}</option>)}</Select></div>
      <List name={["reviews", status]} every={10000} empty="No reviews with this status." load={(cursor) => data(api.GET("/api/v1/risk/reviews", { params: { query: { limit: 25, status: status as "OPEN", ...(cursor ? { cursor } : {}) } } }))}>
        {(rows) => <Table caption="Risk reviews" rows={rows} id={(r) => r.id} columns={[{ name: "Received", cell: (r) => <Link className="underline" to={`/reviews/${r.id}`}>{formatTime(r.created_at)}</Link> }, { name: "Status", cell: (r) => <Status value={r.status} /> }, { name: "Decide before", cell: (r) => formatTime(r.expires_at) }, { name: "Transaction", cell: (r) => <Id value={r.transaction_id} /> }, { name: "Amount", right: true, cell: (r) => shown("amount", (r.transaction as Row).amount) }]} />}
      </List>
    </Page>
  );
}

export function ReviewPage() {
  const { id = "" } = useParams();
  const query = useQuery({ queryKey: ["review", id], queryFn: () => data(api.GET("/api/v1/risk/reviews/{review_id}", { params: { path: { review_id: id } } })) });
  const decide = (decision: "APPROVE" | "REJECT" | "ESCALATE") => (comment: string) => data(api.POST("/api/v1/risk/reviews/{review_id}/decision", { params: { path: { review_id: id } }, body: { decision, comment } }));
  const r = query.data;
  return (
    <Page title="Risk review" actions={r && (r.status === "OPEN" || r.status === "ESCALATED") && (
      <><Act name="Approve" title="Approve the transfer?" summary="The money moves at once." run={decide("APPROVE")} /><Act name="Reject" danger title="Reject the transfer?" summary="The held money becomes available to the sender again." run={decide("REJECT")} />{r.status === "OPEN" && <Act name="Escalate" title="Ask a second analyst?" summary="Somebody else must decide then." run={decide("ESCALATE")} />}</>)}>
      <View query={query}>{(x) => (
        <>
          <div className="grid gap-4 md:grid-cols-2">
            <Panel title="Why it was stopped">
              {x.assessment ? <><ul className="list-disc pl-5">{x.assessment.reasons.map((reason) => <li key={reason}>{words(reason)}</li>)}</ul><Facts items={[["Score", x.assessment.score === null || x.assessment.score === undefined ? "Rules only, no model" : String(x.assessment.score)], ["Model", x.assessment.model_version ?? "None"], ["Rules version", <Id key="r" value={x.assessment.rules_version} />]]} /></> : <p>The Risk Service was not available. The fallback rules sent it here.</p>}
              <Facts items={[["Status", <Status key="s" value={x.status} />], ["Decide before", formatTime(x.expires_at)], ["Comment", x.comment ?? "None"]]} />
            </Panel>
            <Panel title="Transfer"><Facts items={all(x.transaction as Row)} /><p><Link className="underline" to={`/transactions/${x.transaction_id}`}>Show the transaction</Link></p></Panel>
          </div>
          {x.explanation.length > 0 && <Panel title="What raised the score of the model"><Table caption="Reasons of the model" rows={x.explanation} id={(e) => e.feature} columns={[{ name: "Number", cell: (e) => words(e.feature) }, { name: "Here", right: true, cell: (e) => e.value.toFixed(2) }, { name: "Typical", right: true, cell: (e) => e.typical.toFixed(2) }, { name: "Share of the score", right: true, cell: (e) => e.effect.toFixed(3) }]} /></Panel>}
          <Panel title="Indicators"><Facts items={all(x.features as Row | null)} /></Panel>
          <Panel title="Recent transactions of the sender">{x.recent_transactions.length ? <ul className="grid gap-3">{(x.recent_transactions as Row[]).map((t, i) => <li key={i} className="border-b border-rule pb-3 last:border-0"><Facts items={all(t)} /></li>)}</ul> : <p>None.</p>}</Panel>
        </>
      )}</View>
    </Page>
  );
}
