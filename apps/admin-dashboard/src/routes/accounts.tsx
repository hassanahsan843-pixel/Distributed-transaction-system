import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { api, ApiError, data, type Schemas } from "@shared/api-client/index.ts";
import { useForm, useRole } from "@shared/auth/index.tsx";
import { formatTime, parseMoney } from "@shared/money/index.ts";
import { Button, Facts, Input, Money, Notice, Page, Panel, Select, Status, Table, View, words } from "@shared/ui/index.tsx";
import { List } from "@shared/ui/shell.tsx";
import { Act, Approval, Id, Search, useFilters } from "@shared/ui/staff.tsx";

type Account = Schemas["Account"];

export function Accounts() {
  const { get, set } = useFilters();
  const [owner, status] = [get("owner"), get("status")];
  return (
    <Page title="Accounts">
      <div className="grid items-end gap-4 lg:grid-cols-[2fr_1fr]"><Search label="Owner (user ID)" name="owner" /><Select label="Status" value={status} onChange={(e) => set({ status: e.target.value })}><option value="">All</option>{["PENDING_ACTIVATION", "ACTIVE", "SUSPENDED", "CLOSED"].map((s) => <option key={s} value={s}>{words(s)}</option>)}</Select></div>
      <List name={["accounts", owner, status]} empty="No accounts match." load={(cursor) => data(api.GET("/api/v1/accounts", { params: { query: { limit: 50, ...(owner ? { owner_id: owner } : {}), ...(status ? { status: status as "ACTIVE" } : {}), ...(cursor ? { cursor } : {}) } } }))}>
        {(rows) => <Table caption="Accounts" rows={rows} id={(a) => a.id} columns={[{ name: "Number", cell: (a) => <Link className="font-mono underline" to={`/accounts/${a.id}`}>{a.account_number}</Link> }, { name: "Name", cell: (a) => a.display_name }, { name: "Type", cell: (a) => words(a.type) }, { name: "Status", cell: (a) => <Status value={a.status} /> }, { name: "Limit per transfer", right: true, cell: (a) => <Money value={a.per_transfer_limit} /> }, { name: "Limit per day", right: true, cell: (a) => <Money value={a.daily_limit} /> }]} />}
      </List>
    </Page>
  );
}

export function AccountPage() {
  const { id = "" } = useParams();
  const admin = useRole("ADMIN");
  const params = { path: { account_id: id } };
  const query = useQuery({ queryKey: ["account", id], queryFn: () => data(api.GET("/api/v1/accounts/{account_id}", { params })) });
  const balance = useQuery({ queryKey: ["balance", id], queryFn: () => data(api.GET("/api/v1/accounts/{account_id}/balance", { params })) });
  const a = query.data;
  return (
    <Page title={a ? `Account ${a.account_number}` : "Account"} actions={admin && a && (
      <>
        {a.status === "ACTIVE" && <Act name="Suspend" danger title="Suspend this account?" summary="It can neither send nor receive money." run={(reason) => data(api.POST("/api/v1/admin/accounts/{account_id}/suspend", { params, body: { reason } }))} />}
        {a.status === "SUSPENDED" && <Act name="Reactivate" title="Reactivate this account?" summary="It can send and receive money again." run={(reason) => data(api.POST("/api/v1/admin/accounts/{account_id}/reactivate", { params, body: { reason } }))} />}
      </>)}>
      <div className="grid gap-4 md:grid-cols-2">
        <Panel title="Details"><View query={query}>{(x) => <><Facts items={[["Name", x.display_name], ["Status", <Status key="s" value={x.status} />], ["Type", words(x.type)], ["Owner", admin ? <Link key="o" className="underline" to={`/users/${x.owner_id}`}><Id value={x.owner_id} /></Link> : <Id key="o" value={x.owner_id} />], ["Limit per transfer", <Money key="p" value={x.per_transfer_limit} />], ["Limit per day", <Money key="d" value={x.daily_limit} />], ["Opened", formatTime(x.created_at)]]} /><p><Link className="underline" to={`/transactions?account=${x.id}`}>Transactions of this account</Link></p></>}</View></Panel>
        <Panel title="Balance"><View query={balance}>{(b) => <Facts items={[["Booked", <Money key="p" value={b.posted} />], ["Held", <Money key="h" value={b.held} />], ["Available", <Money key="a" value={b.available} />], ["As of", formatTime(b.as_of)]]} />}</View></Panel>
      </div>
      {admin && a && a.status !== "CLOSED" && <Limits key={a.version} account={a} />}
      <Panel title="History">
        <List name={["account-history", id]} empty="Nothing was changed yet." load={(cursor) => data(api.GET("/api/v1/accounts/{account_id}/history", { params: { ...params, query: { limit: 25, ...(cursor ? { cursor } : {}) } } }))}>
          {(rows) => <Table caption="Changes of this account" rows={rows} id={(r) => r.changed_at + r.field} columns={[{ name: "Time", cell: (r) => formatTime(r.changed_at) }, { name: "What", cell: (r) => words(r.field) }, { name: "From", cell: (r) => plain(r.old_value) }, { name: "To", cell: (r) => plain(r.new_value) }, { name: "Reason", cell: (r) => r.reason }, { name: "By", cell: (r) => <Id value={r.changed_by} /> }]} />}
        </List>
      </Panel>
    </Page>
  );
}
const plain = (value: unknown) => (value && typeof value === "object" ? Object.entries(value).map(([k, v]) => `${words(k)}: ${String(v)}`).join(", ") : "–");

function Limits({ account }: { account: Account }) {
  const cache = useQueryClient();
  const [message, setMessage] = useState<string>();
  const form = useForm(async ({ per_transfer_limit = "", daily_limit = "", reason = "" }) => {
    setMessage(undefined);
    const [one, day] = [parseMoney(per_transfer_limit), parseMoney(daily_limit)];
    const fields = { ...(one ? {} : { per_transfer_limit: "Enter an amount like 5000.00." }), ...(day ? {} : { daily_limit: "Enter an amount like 5000.00." }) };
    if (!one || !day) throw new ApiError(422, "CHECK", "", undefined, fields);
    const answer = await data(api.POST("/api/v1/admin/accounts/{account_id}/limits", { params: { path: { account_id: account.id } }, body: { per_transfer_limit: one, daily_limit: day, reason } }));
    setMessage("requested_by" in answer ? "Another administrator must approve these limits before they apply." : "The new limits apply now.");
    await cache.invalidateQueries({ queryKey: ["limit-approvals"] });
  }, { clear: true });
  return (
    <Panel title="Change limits">
      <form onSubmit={form.onSubmit} className="grid max-w-3xl gap-4 sm:grid-cols-2" noValidate>
        <div className="sm:col-span-2">{form.problem}{message && <Notice tone="good">{message}</Notice>}</div>
        <Input label="Limit per transfer in USD" name="per_transfer_limit" inputMode="decimal" defaultValue={account.per_transfer_limit} error={form.fields.per_transfer_limit} />
        <Input label="Limit per day in USD" name="daily_limit" inputMode="decimal" defaultValue={account.daily_limit} error={form.fields.daily_limit} />
        <div className="sm:col-span-2"><Input label="Reason" hint="It is kept in the audit log." name="reason" maxLength={500} autoComplete="off" error={form.fields.reason} /></div>
        <div><Button type="submit" look="primary" busy={form.busy}>Change limits</Button></div>
      </form>
    </Panel>
  );
}

export function LimitApprovals() {
  const { get, set } = useFilters();
  const status = get("status") || "PENDING";
  return (
    <Page title="Limit approvals">
      <div className="max-w-xs"><Select label="Status" value={status} onChange={(e) => set({ status: e.target.value })}>{["PENDING", "APPROVED", "REJECTED", "EXPIRED"].map((s) => <option key={s} value={s}>{words(s)}</option>)}</Select></div>
      <List name={["limit-approvals", status]} every={15000} empty="Nothing waits for a decision." load={(cursor) => data(api.GET("/api/v1/limit-approvals", { params: { query: { limit: 25, status: status as "PENDING", ...(cursor ? { cursor } : {}) } } }))}>
        {(rows) => rows.map((r) => <Approval key={r.id} item={r} title="New limits" facts={[["Account", <Link key="a" className="underline" to={`/accounts/${r.account_id}`}><Id value={r.account_id} /></Link>], ["Per transfer", <Money key="p" value={r.per_transfer_limit} />], ["Per day", <Money key="d" value={r.daily_limit} />]]}
          decide={(yes, reason) => data(yes ? api.POST("/api/v1/limit-approvals/{approval_id}/approve", { params: { path: { approval_id: r.id } }, body: { reason } }) : api.POST("/api/v1/limit-approvals/{approval_id}/reject", { params: { path: { approval_id: r.id } }, body: { reason } }))} />)}
      </List>
    </Page>
  );
}
