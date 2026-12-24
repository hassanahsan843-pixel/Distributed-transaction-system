import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, ApiError, data } from "@shared/api-client/index.ts";
import { useForm } from "@shared/auth/index.tsx";
import { formatTime, parseMoney } from "@shared/money/index.ts";
import { Button, Facts, Input, Money, Notice, Page, Panel, Select, Table, View, words } from "@shared/ui/index.tsx";
import { List } from "@shared/ui/shell.tsx";
import { Approval, Id, Search, useFilters } from "@shared/ui/staff.tsx";

export function Ledger() {
  const { get } = useFilters();
  const [journal, account] = [get("journal"), get("account")];
  const trial = useQuery({ queryKey: ["trial"], queryFn: () => data(api.GET("/api/v1/ledger/trial-balance", {})) });
  const found = useQuery({ queryKey: ["journal", journal], enabled: !!journal, queryFn: () => data(api.GET("/api/v1/ledger/journals/{journal_id}", { params: { path: { journal_id: journal } } })) });
  return (
    <Page title="Ledger">
      <Panel title="Trial balance"><View query={trial}>{(t) => <><Table caption="Trial balance" rows={t.totals} id={(r) => r.currency} columns={[{ name: "Currency", cell: (r) => r.currency }, { name: "Debits", right: true, cell: (r) => <Money value={r.debits} currency={r.currency} /> }, { name: "Credits", right: true, cell: (r) => <Money value={r.credits} currency={r.currency} /> }, { name: "Result", cell: (r) => (r.balanced ? "✓ Balanced" : "✕ Not balanced") }]} /><p className="text-sm text-soft">As of {formatTime(t.as_of)}</p></>}</View></Panel>
      <div className="grid gap-4 lg:grid-cols-2"><Search label="Journal ID" name="journal" /><Search label="Entries of an account (ID)" name="account" /></div>
      {journal && <Panel title="Journal"><View query={found}>{(j) => <><Facts items={[["Type", words(j.type)], ["Booked", formatTime(j.posted_at)], ["Transaction", <Link key="t" className="underline" to={`/transactions/${j.transaction_id}`}><Id value={j.transaction_id} /></Link>], ["Description", j.description ?? "None"], ["Reverses", <Id key="r" value={j.reverses_journal_id} />]]} /><Entries rows={j.entries} /></>}</View></Panel>}
      {account && <Panel title="Entries"><List name={["entries", account]} empty="This account has no entries." load={(cursor) => data(api.GET("/api/v1/ledger/accounts/{account_id}/entries", { params: { path: { account_id: account }, query: { limit: 50, ...(cursor ? { cursor } : {}) } } }))}>{(rows) => <Entries rows={rows} />}</List></Panel>}
    </Page>
  );
}
type Entry = { journal_id: string; line_no: number; account_id: string; side: string; amount: string; currency: string; balance_after?: string | null; posted_at: string };
const Entries = ({ rows }: { rows: Entry[] }) => <Table caption="Entries" rows={rows} id={(e) => `${e.journal_id}-${e.line_no}`} columns={[{ name: "Booked", cell: (e) => formatTime(e.posted_at) }, { name: "Journal", cell: (e) => <Link className="underline" to={`/ledger?journal=${e.journal_id}`}><Id value={e.journal_id} /></Link> }, { name: "Account", cell: (e) => <Id value={e.account_id} /> }, { name: "Debit", right: true, cell: (e) => (e.side === "DEBIT" ? <Money value={e.amount} currency={e.currency} /> : "") }, { name: "Credit", right: true, cell: (e) => (e.side === "CREDIT" ? <Money value={e.amount} currency={e.currency} /> : "") }, { name: "Balance after", right: true, cell: (e) => (e.balance_after ? <Money value={e.balance_after} currency={e.currency} /> : "–") }]} />;

export function Approvals() {
  const { get, set } = useFilters();
  const status = get("status") || "PENDING";
  return (
    <Page title="Approvals">
      <div className="max-w-xs"><Select label="Status" value={status} onChange={(e) => set({ status: e.target.value })}>{["PENDING", "APPROVED", "REJECTED", "EXPIRED"].map((s) => <option key={s} value={s}>{words(s)}</option>)}</Select></div>
      <List name={["approvals", status]} every={15000} empty="Nothing waits for a decision." load={(cursor) => data(api.GET("/api/v1/transaction-approvals", { params: { query: { limit: 25, status: status as "PENDING", ...(cursor ? { cursor } : {}) } } }))}>
        {(rows) => rows.map((r) => <Approval key={r.id} item={r} title={words(r.kind)}
          facts={[...Object.entries(r.details).map(([k, v]): [string, React.ReactNode] => [words(k), k === "amount" ? <Money value={String(v)} /> : <Id value={String(v)} />]), ...(r.transaction_id ? [["Transaction", <Link key="t" className="underline" to={`/transactions/${r.transaction_id}`}><Id value={r.transaction_id} /></Link>] as [string, React.ReactNode]] : [])]}
          decide={(yes, reason) => data(yes ? api.POST("/api/v1/transaction-approvals/{approval_id}/approve", { params: { path: { approval_id: r.id } }, body: { reason } }) : api.POST("/api/v1/transaction-approvals/{approval_id}/reject", { params: { path: { approval_id: r.id } }, body: { reason } }))} />)}
      </List>
    </Page>
  );
}

const amountOf = (text: string) => {
  const value = parseMoney(text);
  if (!value) throw new ApiError(422, "CHECK", "", undefined, { amount: "Enter an amount like 25.00." });
  return value;
};

/** Values that did not change keep their key, so a repeated request books once. */
function useKey() {
  const [last, setLast] = useState({ values: "", key: "" });
  const keyFor = (values: object) => {
    const text = JSON.stringify(values);
    const key = last.values === text ? last.key : crypto.randomUUID();
    setLast({ values: text, key });
    return key;
  };
  /** After a success, the same values again are a new booking. */
  return [keyFor, () => setLast({ values: "", key: "" })] as const;
}

export function Booking() {
  return <Page title="Deposits and adjustments"><div className="grid gap-4 lg:grid-cols-2"><Deposit /><Adjustment /></div></Page>;
}

function Deposit() {
  const [keyFor, renew] = useKey();
  const [done, setDone] = useState<{ id: string; waits: boolean }>();
  const form = useForm(async ({ account_id = "", amount = "", external_reference = "", reason = "" }) => {
    setDone(undefined);
    const body = { account_id: account_id.trim(), amount: amountOf(amount), currency: "USD" as const, external_reference: external_reference.trim(), reason: reason.trim() };
    const answer = await data(api.POST("/api/v1/deposits", { params: { header: { "Idempotency-Key": keyFor(body) } }, body }));
    renew();
    setDone({ id: answer.id, waits: "requested_by" in answer });
  }, { clear: true });
  return (
    <Panel title="Deposit">
      <form onSubmit={form.onSubmit} className="grid gap-4">
        {form.problem}
        {done && <Notice tone="good">{done.waits ? "Another person in Finance must approve this deposit." : <Link className="underline" to={`/transactions/${done.id}`}>The deposit is booked. Show it</Link>}</Notice>}
        <Input label="Account ID" name="account_id" required autoComplete="off" error={form.fields.account_id} />
        <Input label="Amount in USD" name="amount" inputMode="decimal" required autoComplete="off" error={form.fields.amount} />
        <Input label="Reference of the incoming payment" hint="Each reference can be booked once." name="external_reference" required autoComplete="off" error={form.fields.external_reference} />
        <Input label="Reason" name="reason" minLength={3} required autoComplete="off" error={form.fields.reason} />
        <div><Button type="submit" look="primary" busy={form.busy}>Book deposit</Button></div>
      </form>
    </Panel>
  );
}

function Adjustment() {
  const [keyFor, renew] = useKey();
  const [done, setDone] = useState(false);
  const form = useForm(async ({ account_id = "", amount = "", direction = "", reason = "" }) => {
    setDone(false);
    const body = { account_id: account_id.trim(), direction: direction as "CREDIT_CUSTOMER", amount: amountOf(amount), currency: "USD" as const, reason: reason.trim() };
    await data(api.POST("/api/v1/adjustments", { params: { header: { "Idempotency-Key": keyFor(body) } }, body }));
    renew();
    setDone(true);
  }, { clear: true });
  return (
    <Panel title="Adjustment">
      <form onSubmit={form.onSubmit} className="grid gap-4">
        {form.problem}{done && <Notice tone="good">Another person in Finance must approve this adjustment.</Notice>}
        <Input label="Account ID" name="account_id" required autoComplete="off" error={form.fields.account_id} />
        <Select label="Direction" name="direction"><option value="CREDIT_CUSTOMER">Add to the customer's account</option><option value="DEBIT_CUSTOMER">Take from the customer's account</option></Select>
        <Input label="Amount in USD" name="amount" inputMode="decimal" required autoComplete="off" error={form.fields.amount} />
        <Input label="Reason" name="reason" minLength={3} required autoComplete="off" error={form.fields.reason} />
        <div><Button type="submit" look="primary" busy={form.busy}>Request adjustment</Button></div>
      </form>
    </Panel>
  );
}

export function Reports() {
  const today = new Date().toISOString().slice(0, 10);
  const [order, setOrder] = useState<string>();
  const report = useQuery({ queryKey: ["report", order], enabled: !!order, queryFn: () => data(api.GET("/api/v1/reports/{report_id}", { params: { path: { report_id: order ?? "" } } })), refetchInterval: (q) => (["READY", "FAILED"].includes(q.state.data?.status ?? "") ? false : 1500) });
  const form = useForm(async ({ kind = "", from = "", to = "" }) => {
    if (from > to) throw new Error("The first day must not be after the last day.");
    setOrder((await data(api.POST("/api/v1/reports", { body: { kind: kind as "FAILURES", period_from: from, period_to: to } }))).id);
  });
  return (
    <Page title="Reports">
      <Panel>
        <form onSubmit={form.onSubmit} className="grid items-end gap-4 sm:grid-cols-4">
          <Select label="Report" name="kind"><option value="DAILY_SUMMARY">Daily summary</option><option value="FAILURES">Failed transactions</option><option value="RISK">Risk decisions</option></Select>
          <Input label="First day" type="date" name="from" max={today} defaultValue={`${today.slice(0, 8)}01`} required error={form.fields.period_from} /><Input label="Last day" type="date" name="to" max={today} defaultValue={today} required error={form.fields.period_to} />
          <Button type="submit" look="primary" busy={form.busy}>Create report</Button>
        </form>
        {form.problem}
        {order && <View query={report}>{(r) => (r.status === "READY" && r.download_url ? <Notice tone="good"><a className="underline" href={r.download_url}>Download the report</a>. The link works for 5 minutes.</Notice> : r.status === "FAILED" ? <Notice tone="bad">The report could not be created. Order it again.</Notice> : <p role="status">The report is being created…</p>)}</View>}
      </Panel>
    </Page>
  );
}
