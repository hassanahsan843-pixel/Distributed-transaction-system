import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { Link, useParams } from "react-router";
import { api, data, type Schemas } from "@shared/api-client/index.ts";
import { formatTime } from "@shared/money/index.ts";
import { Facts, Money, Page, Panel, Select, Status, Table, View, words } from "./index.tsx";
import { List } from "./shell.tsx";
import { Id, Search, useFilters } from "./staff.tsx";
import { FINAL, pollEvery, reasonOf } from "./transaction.tsx";

const STATUSES = ["PENDING", "VALIDATING", "RISK_CHECK", "UNDER_REVIEW", "PROCESSING", "POSTED", ...FINAL];

export function StaffTransactions() {
  const { get, set } = useFilters();
  const [account, status, type] = [get("account"), get("status"), get("type")];
  return (
    <Page title="Transactions">
      <div className="grid items-end gap-4 lg:grid-cols-[2fr_1fr_1fr]">
        <Search label="Account ID" name="account" />
        <Select label="Status" value={status} onChange={(e) => set({ status: e.target.value })}><option value="">All</option>{STATUSES.map((s) => <option key={s} value={s}>{words(s)}</option>)}</Select>
        <Select label="Type" value={type} onChange={(e) => set({ type: e.target.value })}><option value="">All</option>{["TRANSFER", "DEPOSIT", "REVERSAL", "ADJUSTMENT"].map((s) => <option key={s} value={s}>{words(s)}</option>)}</Select>
      </div>
      <List name={["transactions", account, status, type]} empty="No transactions match." load={(cursor) => data(api.GET("/api/v1/transactions", { params: { query: { limit: 50, ...(account ? { account_id: account } : {}), ...(status ? { status: status as "PENDING" } : {}), ...(type ? { type: type as "TRANSFER" } : {}), ...(cursor ? { cursor } : {}) } } }))}>
        {(rows) => <Table caption="Transactions" rows={rows} id={(t) => t.id} columns={[
          { name: "Time", cell: (t) => <Link className="underline" to={`/transactions/${t.id}`}>{formatTime(t.created_at)}</Link> },
          { name: "Type", cell: (t) => words(t.type) }, { name: "Status", cell: (t) => <Status value={t.status} /> },
          { name: "From", cell: (t) => <Id value={t.source_account_id} /> }, { name: "To", cell: (t) => <Id value={t.destination_account_id} /> },
          { name: "Amount", right: true, cell: (t) => <Money value={t.amount} currency={t.currency} /> }]} />}
      </List>
    </Page>
  );
}

export function StaffTransaction({ actions, children }: { actions?: (t: Schemas["TransactionDetail"]) => ReactNode; children?: (t: Schemas["TransactionDetail"]) => ReactNode }) {
  const { id = "" } = useParams();
  const [opened] = useState(() => Date.now());
  const query = useQuery({ queryKey: ["transaction", id], refetchInterval: pollEvery(opened), queryFn: () => data(api.GET("/api/v1/transactions/{transaction_id}", { params: { path: { transaction_id: id } } })) });
  const other = (to: string | null | undefined) => (to ? <Link className="underline" to={`/transactions/${to}`}><Id value={to} /></Link> : "None");
  return (
    <Page title="Transaction" actions={query.data && actions?.(query.data)}>
      <View query={query}>{(t) => (
        <>
          <Panel>
            <Money value={t.amount} currency={t.currency} large /><Status value={t.status} />
            <Facts items={[["Type", words(t.type)], ["Reason", reasonOf(t.reason_code) ?? "None"], ["Message", t.description ?? "None"], ["From", <Id key="s" value={t.source_account_id} />], ["To", <Id key="d" value={t.destination_account_id} />], ["Started", formatTime(t.created_at)], ["Reverses", other(t.reverses_transaction_id)], ["Reversed by", other(t.reversal_transaction_id)],
              ...(t.risk ? [["Risk check", Object.entries(t.risk).filter(([, v]) => v !== null).map(([k, v]) => `${words(k)}: ${Array.isArray(v) ? v.map((x) => words(String(x))).join(", ") : String(v)}`).join(" · ")] as [string, string]] : []), ["Transaction ID", <Id key="i" value={t.id} />], ["Journal ID", <Id key="j" value={t.journal_id} />]]} />
          </Panel>
          <Panel title="Progress"><ol className="grid gap-2">{t.status_history.map((h, i) => <li key={i} className="flex flex-wrap justify-between gap-3"><Status value={String(h.status)} /><span className="text-soft">{formatTime(String(h.changed_at))}</span></li>)}</ol></Panel>
          {children?.(t)}
        </>
      )}</View>
    </Page>
  );
}
