import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { api, data, type Schemas } from "@shared/api-client/index.ts";
import { useForm, useMe } from "@shared/auth/index.tsx";
import { formatTime } from "@shared/money/index.ts";
import { Button, Facts, Input, Notice, Page, Panel, Select, Status, Table, View, words } from "@shared/ui/index.tsx";
import { List } from "@shared/ui/shell.tsx";
import { Act, Id, Search, useFilters } from "@shared/ui/staff.tsx";

const ROLES = ["CUSTOMER", "ADMIN", "FINANCE", "RISK", "AUDITOR", "OPERATOR"] as const;

export function Users() {
  const { get, set } = useFilters();
  const [email, status] = [get("email"), get("status")];
  return (
    <Page title="Users">
      <div className="grid items-end gap-4 lg:grid-cols-[2fr_1fr]"><Search label="Email" name="email" /><Select label="Status" value={status} onChange={(e) => set({ status: e.target.value })}><option value="">All</option>{["ACTIVE", "UNVERIFIED", "SUSPENDED"].map((s) => <option key={s} value={s}>{words(s)}</option>)}</Select></div>
      <List name={["users", email, status]} empty="No users match." load={(cursor) => data(api.GET("/api/v1/admin/users", { params: { query: { limit: 50, ...(email ? { email } : {}), ...(status ? { status: status as "ACTIVE" } : {}), ...(cursor ? { cursor } : {}) } } }))}>
        {(rows) => <Table caption="Users" rows={rows} id={(u) => u.id} columns={[{ name: "Name", cell: (u) => <Link className="underline" to={`/users/${u.id}`}>{u.full_name}</Link> }, { name: "Email", cell: (u) => u.email }, { name: "Status", cell: (u) => <Status value={u.status} /> }, { name: "Roles", cell: (u) => u.roles.map(words).join(", ") }]} />}
      </List>
    </Page>
  );
}

export function UserPage() {
  const { id = "" } = useParams();
  const { user: me } = useMe();
  const params = { path: { user_id: id } };
  const query = useQuery({ queryKey: ["user", id], queryFn: () => data(api.GET("/api/v1/admin/users/{user_id}", { params })) });
  const u = query.data;
  return (
    <Page title={u?.full_name ?? "User"} actions={u && u.id !== me.id && (
      <>
        {u.status === "ACTIVE" && <Act name="Suspend" danger title={`Suspend ${u.full_name}?`} summary="The user is signed out everywhere and cannot sign in." run={(reason) => data(api.POST("/api/v1/admin/users/{user_id}/suspend", { params, body: { reason } }))} />}
        {u.status === "SUSPENDED" && <Act name="Reactivate" title={`Reactivate ${u.full_name}?`} summary="The user can sign in again." run={(reason) => data(api.POST("/api/v1/admin/users/{user_id}/reactivate", { params, body: { reason } }))} />}
      </>)}>
      <View query={query}>{(user) => (
        <div className="grid gap-4 md:grid-cols-2">
          <Panel title="Details"><Facts items={[["Email", user.email], ["Status", <Status key="s" value={user.status} />], ["Roles", user.roles.map(words).join(", ") || "None"], ["Registered", formatTime(user.created_at)], ["User ID", <Id key="i" value={user.id} />]]} />
            <p className="flex flex-wrap gap-x-6 gap-y-2"><Link className="underline" to={`/accounts?owner=${user.id}`}>Accounts of this user</Link><Link className="underline" to={`/audit?actor_id=${user.id}`}>What this user did</Link></p></Panel>
          {user.id === me.id ? <Panel title="Roles"><p>Another administrator must change your roles.</p></Panel> : <Roles key={user.version} user={user} />}
        </div>
      )}</View>
    </Page>
  );
}

function Roles({ user }: { user: Schemas["User"] }) {
  const cache = useQueryClient();
  const [saved, setSaved] = useState(false);
  const form = useForm(async (values) => {
    setSaved(false);
    const roles = ROLES.filter((r) => values[r]);
    await data(api.PUT("/api/v1/admin/users/{user_id}/roles", { params: { path: { user_id: user.id }, header: { "If-Match": `"${user.version}"` } }, body: { roles, reason: values.reason ?? "" } }));
    setSaved(true);
    await cache.invalidateQueries();
  });
  return (
    <Panel title="Roles">
      <form onSubmit={form.onSubmit} className="grid gap-4">
        {form.problem}{saved && <Notice tone="good">The roles are saved.</Notice>}
        <fieldset className="grid grid-cols-2 gap-x-4"><legend className="sr-only">Roles</legend>{ROLES.map((r) => <label key={r} className="flex min-h-11 items-center gap-3"><input type="checkbox" name={r} defaultChecked={user.roles.includes(r)} className="size-5 accent-(--accent)" />{words(r)}</label>)}</fieldset>
        <Input label="Reason" hint="It is kept in the audit log." name="reason" minLength={3} maxLength={500} required autoComplete="off" error={form.fields.reason} />
        <div><Button type="submit" look="primary" busy={form.busy}>Save roles</Button></div>
      </form>
    </Panel>
  );
}
