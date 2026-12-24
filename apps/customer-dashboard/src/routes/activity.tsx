import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { api, data, type Schemas } from "@shared/api-client/index.ts";
import { formatTime } from "@shared/money/index.ts";
import { Button, Facts, Money, Notice, Page, Progress, Panel, ReasonDialog, Select, Status, Table, View, words } from "@shared/ui/index.tsx";
import { List } from "@shared/ui/shell.tsx";
import { FINAL, pollEvery, reasonOf } from "@shared/ui/transaction.tsx";
import { useAccounts } from "./accounts.tsx";

export function Activity() {
  const [search, setSearch] = useSearchParams();
  const accounts = useAccounts();
  const own = new Set(accounts.data?.items.map((a) => a.id));
  const account = search.get("account") ?? "";
  const status = search.get("status") ?? "";
  const change = (name: string, value: string) => setSearch((old) => { if (value) old.set(name, value); else old.delete(name); return old; }, { replace: true });
  const direction = (t: Schemas["Transaction"]) => (own.has(t.source_account_id) ? (own.has(t.destination_account_id) ? "Between your accounts" : "Sent") : "Received");
  return (
    <Page title="Activity">
      <div className="grid max-w-xl gap-4 sm:grid-cols-2">
        <Select label="Account" value={account} onChange={(e) => change("account", e.target.value)}><option value="">All accounts</option>{accounts.data?.items.map((a) => <option key={a.id} value={a.id}>{a.display_name}</option>)}</Select>
        <Select label="Status" value={status} onChange={(e) => change("status", e.target.value)}><option value="">All</option>{["COMPLETED", "UNDER_REVIEW", "REJECTED", "CANCELLED", "REVERSED"].map((s) => <option key={s} value={s}>{words(s)}</option>)}</Select>
      </div>
      <List name={["transactions", account, status]} every={15000} empty="No transactions match."
        load={(cursor) => data(api.GET("/api/v1/transactions", { params: { query: { limit: 25, ...(account ? { account_id: account } : {}), ...(status ? { status: status as "COMPLETED" } : {}), ...(cursor ? { cursor } : {}) } } }))}>
        {(rows) => <Table caption="Your transactions" rows={rows} id={(t) => t.id} columns={[
          { name: "Time", cell: (t) => <Link className="underline" to={`/transactions/${t.id}`}>{formatTime(t.created_at)}</Link> },
          { name: "What", cell: (t) => <>{t.type === "TRANSFER" ? direction(t) : words(t.type)}{t.description && <span className="block text-sm text-soft">{t.description}</span>}</> },
          { name: "Status", cell: (t) => <Status value={t.status} /> },
          { name: "Amount", right: true, cell: (t) => <Money value={t.amount} currency={t.currency} /> },
        ]} />}
      </List>
    </Page>
  );
}

/** An own account by its name. Of other people, the bank shows only the ID of the account. */
function Side({ id }: { id: string }) {
  const own = useQuery({ queryKey: ["accounts", "names"], queryFn: () => data(api.GET("/api/v1/accounts", { params: { query: { limit: 100 } } })) });
  const found = own.data?.items.find((a) => a.id === id);
  return found ? <Link className="underline" to={`/accounts/${id}`}>{found.display_name}</Link> : <span className="font-mono text-sm break-all">{id}</span>;
}

export function TransactionPage() {
  const { id = "" } = useParams();
  const cache = useQueryClient();
  const [opened] = useState(() => Date.now());
  const [cancelling, setCancelling] = useState(false);
  const query = useQuery({ queryKey: ["transaction", id], refetchInterval: pollEvery(opened), queryFn: () => data(api.GET("/api/v1/transactions/{transaction_id}", { params: { path: { transaction_id: id } } })) });
  const status = query.data?.status;
  const ended = !!status && FINAL.includes(status);
  useEffect(() => { if (ended) void cache.invalidateQueries({ queryKey: ["balance"] }); }, [ended, cache]);
  return (
    <Page title={query.data ? words(query.data.type) : "Transaction"} actions={query.data?.can_cancel && <Button look="danger" onClick={() => setCancelling(true)}>Cancel the transfer</Button>}>
      <View query={query}>{(t) => (
        <>
          <Panel>
            <Money value={t.amount} currency={t.currency} large />
            <p role="status" className="text-lg"><Status value={t.status} /></p>
            {t.status === "UNDER_REVIEW" && <Notice>We are reviewing this transfer. The money is held in your account until then, for 24 hours at most.</Notice>}
            {t.reason_code && <p>{reasonOf(t.reason_code)}</p>}
            <Facts items={[["From", <Side key="f" id={t.source_account_id} />], ["To", <Side key="t" id={t.destination_account_id} />], ["Message", t.description ?? "None"], ["Started", formatTime(t.created_at)], ...(t.completed_at ? [["Completed", formatTime(t.completed_at)] as [string, string]] : []), ["Reference", <span key="r" className="font-mono text-sm">{t.id}</span>],
              ...(t.reversal_transaction_id ? [["Reversed by", <Link key="v" className="underline" to={`/transactions/${t.reversal_transaction_id}`}>This transaction</Link>] as [string, React.ReactNode]] : [])]} />
          </Panel>
          <Panel title="Progress"><Progress steps={t.status_history} /></Panel>
        </>
      )}</View>
      <ReasonDialog open={cancelling} title="Cancel this transfer?" summary="The money that is held for it becomes available again." action="Cancel the transfer" danger onClose={() => setCancelling(false)}
        onConfirm={async (reason) => { await data(api.POST("/api/v1/transactions/{transaction_id}/cancel", { params: { path: { transaction_id: id } }, body: { reason } })); await cache.invalidateQueries(); }} />
    </Page>
  );
}
