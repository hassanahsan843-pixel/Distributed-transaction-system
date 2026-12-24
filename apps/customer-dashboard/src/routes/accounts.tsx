import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { api, data, type Schemas } from "@shared/api-client/index.ts";
import { useForm } from "@shared/auth/index.tsx";
import { formatTime } from "@shared/money/index.ts";
import { Button, Facts, Input, Money, Notice, Page, Panel, ReasonDialog, Select, Status, Table, View, words } from "@shared/ui/index.tsx";
import { List } from "@shared/ui/shell.tsx";

type Account = Schemas["Account"];

export const useAccounts = () => useQuery({ queryKey: ["accounts"], queryFn: () => data(api.GET("/api/v1/accounts", { params: { query: { limit: 100 } } })), refetchInterval: (q) => (q.state.data?.items.some((a) => a.status === "PENDING_ACTIVATION") ? 2000 : false) });
export const useBalance = (id: string, enabled = true) => useQuery({ queryKey: ["balance", id], enabled, queryFn: () => data(api.GET("/api/v1/accounts/{account_id}/balance", { params: { path: { account_id: id } } })) });

function Card({ account }: { account: Account }) {
  const balance = useBalance(account.id, account.status !== "PENDING_ACTIVATION");
  return (
    <article className="grid content-start gap-4 rounded-lg border border-rule bg-sheet p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-2"><h2 className="min-w-0 text-xl break-words"><Link className="underline" to={`/accounts/${account.id}`}>{account.display_name}</Link></h2><Status value={account.status} /></div>
      {account.status === "PENDING_ACTIVATION" ? <p className="text-soft">The account will be ready in a moment.</p> : <View query={balance}>{(b) => <div><Money value={b.available} currency={b.currency} large /><p className="text-sm text-soft">available at {formatTime(b.as_of)}</p></div>}</View>}
      <p className="font-mono text-sm text-soft">{account.account_number}</p>
    </article>
  );
}

export function Home() {
  const accounts = useAccounts();
  const [opening, setOpening] = useState(false);
  return (
    <Page title="Accounts" actions={<Button onClick={() => setOpening(!opening)} aria-expanded={opening}>Open another account</Button>}>
      {opening && <Open onDone={() => setOpening(false)} />}
      <View query={accounts} isEmpty={(d) => d.items.length === 0} empty="You have no account yet. Open one to receive and send money.">
        {(d) => <div className="grid gap-4 md:grid-cols-2">{d.items.map((a) => <Card key={a.id} account={a} />)}</div>}
      </View>
    </Page>
  );
}

function Open({ onDone }: { onDone: () => void }) {
  const cache = useQueryClient();
  const [key] = useState(() => crypto.randomUUID()); // one account, however often the button is pressed
  const form = useForm(async ({ display_name = "", type = "" }) => {
    await data(api.POST("/api/v1/accounts", { params: { header: { "Idempotency-Key": key } }, body: { display_name, type: type as Account["type"], currency: "USD" } }));
    await cache.invalidateQueries({ queryKey: ["accounts"] });
    onDone();
  });
  return (
    <Panel title="New account">
      <form onSubmit={form.onSubmit} className="grid max-w-md gap-4">
        {form.problem}
        <Input label="Name" hint="Only you see it." name="display_name" maxLength={60} required error={form.fields.display_name} />
        <Select label="Type" name="type" error={form.fields.type}>{["CHECKING", "SAVINGS", "BUSINESS"].map((t) => <option key={t} value={t}>{words(t)}</option>)}</Select>
        <div className="flex gap-2"><Button type="submit" look="primary" busy={form.busy}>Open the account</Button><Button onClick={onDone}>Cancel</Button></div>
      </form>
    </Panel>
  );
}

export function AccountPage() {
  const { id = "" } = useParams();
  const cache = useQueryClient();
  const [closing, setClosing] = useState(false);
  const account = useQuery({ queryKey: ["account", id], queryFn: () => data(api.GET("/api/v1/accounts/{account_id}", { params: { path: { account_id: id } } })) });
  const balance = useBalance(id);
  const name = account.data?.display_name ?? "Account";
  return (
    <Page title={name} actions={account.data?.status === "ACTIVE" && <Button look="danger" onClick={() => setClosing(true)}>Close the account</Button>}>
      <div className="grid gap-4 md:grid-cols-2">
        <Panel title="Balance"><View query={balance}>{(b) => <><Money value={b.available} currency={b.currency} large /><Facts items={[["Booked", <Money key="p" value={b.posted} />], ["Held for transfers", <Money key="h" value={b.held} />], ["Available", <Money key="a" value={b.available} />], ["As of", formatTime(b.as_of)]]} /></>}</View></Panel>
        <Panel title="Details"><View query={account}>{(a) => <Facts items={[["Account number", <span key="n" className="font-mono">{a.account_number}</span>], ["Type", words(a.type)], ["Status", <Status key="s" value={a.status} />], ["Limit for one transfer", <Money key="l" value={a.per_transfer_limit} />], ["Limit for one day", <Money key="d" value={a.daily_limit} />], ["Opened", formatTime(a.created_at)]]} />}</View></Panel>
      </div>
      <Statement account={id} />
      <Panel title="Balance history">
        <List name={["history", id]} empty="No movements yet." load={(cursor) => data(api.GET("/api/v1/accounts/{account_id}/balance-history", { params: { path: { account_id: id }, query: { limit: 25, ...(cursor ? { cursor } : {}) } } }))}>
          {(rows) => <Table caption="Balance after each change" rows={rows} id={(r) => String(r.version)} columns={[{ name: "Time", cell: (r) => formatTime(r.occurred_at) }, { name: "Booked", right: true, cell: (r) => <Money value={r.posted} /> }, { name: "Held", right: true, cell: (r) => <Money value={r.held} /> }, { name: "Available", right: true, cell: (r) => <Money value={r.available} /> }]} />}
        </List>
      </Panel>
      <ReasonDialog open={closing} title={`Close ${name}?`} summary="A closed account cannot be opened again. Its balance must be zero." action="Close the account" danger onClose={() => setClosing(false)}
        onConfirm={async (reason) => { await data(api.POST("/api/v1/accounts/{account_id}/close", { params: { path: { account_id: id } }, body: { reason } })); await cache.invalidateQueries(); }} />
    </Page>
  );
}

function Statement({ account }: { account: string }) {
  const today = new Date().toISOString().slice(0, 10);
  const [order, setOrder] = useState<string>();
  const report = useQuery({
    queryKey: ["report", order], enabled: !!order, queryFn: () => data(api.GET("/api/v1/reports/{report_id}", { params: { path: { report_id: order ?? "" } } })),
    refetchInterval: (q) => (["READY", "FAILED"].includes(q.state.data?.status ?? "") ? false : 1500),
  });
  const form = useForm(async ({ from = "", to = "", format = "" }) => {
    if (from > to) throw new Error("The first day must not be after the last day.");
    setOrder((await data(api.POST("/api/v1/accounts/{account_id}/statements", { params: { path: { account_id: account } }, body: { period_from: from, period_to: to, format: format as "PDF" | "CSV" } }))).id);
  });
  return (
    <Panel title="Statement">
      <form onSubmit={form.onSubmit} className="grid items-end gap-4 sm:grid-cols-4">
        <Input label="First day" type="date" name="from" max={today} defaultValue={`${today.slice(0, 8)}01`} required error={form.fields.period_from} />
        <Input label="Last day" type="date" name="to" max={today} defaultValue={today} required error={form.fields.period_to} />
        <Select label="Format" name="format"><option value="PDF">PDF</option><option value="CSV">CSV (spreadsheet)</option></Select>
        <Button type="submit" busy={form.busy}>Create statement</Button>
      </form>
      {form.problem}
      {order && <View query={report}>{(r) => r.status === "READY" && r.download_url
        ? <Notice tone="good"><a className="underline" href={r.download_url}>Download the statement</a>. The link works for 5 minutes.{" "}<Button onClick={() => void report.refetch()}>Get a new link</Button></Notice>
        : r.status === "FAILED" ? <Notice tone="bad">The statement could not be created. Order it again.</Notice> : <p role="status">Your statement is being created…</p>}</View>}
    </Panel>
  );
}
