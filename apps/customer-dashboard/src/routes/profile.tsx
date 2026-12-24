import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, data } from "@shared/api-client/index.ts";
import { useForm, useMe } from "@shared/auth/index.tsx";
import { setToken } from "@shared/auth/session.ts";
import { formatTime } from "@shared/money/index.ts";
import { Button, explain, Input, Notice, Page, Panel, View, words } from "@shared/ui/index.tsx";
import { List } from "@shared/ui/shell.tsx";

export function Messages() {
  const cache = useQueryClient();
  const read = async (id: string) => { await data(api.POST("/api/v1/notifications/{notification_id}/read", { params: { path: { notification_id: id } } })); await cache.invalidateQueries({ queryKey: ["messages"] }); };
  return (
    <Page title="Messages">
      <List name={["messages"]} every={20000} empty="No messages." load={(cursor) => data(api.GET("/api/v1/notifications", { params: { query: { limit: 25, ...(cursor ? { cursor } : {}) } } }))}>
        {(rows) => <ul className="grid gap-3">{rows.map((m) => (
          <li key={m.id} className="flex flex-wrap items-start justify-between gap-3 rounded-lg border border-rule bg-sheet p-4">
            <div className="min-w-0"><p className={m.read ? "" : "font-bold"}>{m.title}{!m.read && " (new)"}</p><p>{m.text}</p><p className="text-sm text-soft">{formatTime(m.created_at)}{m.transaction_id && <> · <Link className="underline" to={`/transactions/${m.transaction_id}`}>Show the transaction</Link></>}</p></div>
            {!m.read && <Button aria-label={`Mark as read: ${m.title}`} onClick={() => void read(m.id).catch(() => undefined)}>Mark as read</Button>}
          </li>))}</ul>}
      </List>
    </Page>
  );
}

export function Profile() {
  const { user } = useMe();
  const cache = useQueryClient();
  const [saved, setSaved] = useState(false);
  const [failed, setFailed] = useState<unknown>();
  const form = useForm(async ({ full_name = "" }) => {
    setSaved(false);
    await data(api.PATCH("/api/v1/users/me", { params: { header: { "If-Match": `"${user.version}"` } }, body: { full_name } }));
    await cache.invalidateQueries({ queryKey: ["me"] });
    setSaved(true);
  });
  const everywhere = async () => { try { await data(api.POST("/api/v1/auth/logout-all", {})); sessionStorage.clear(); setToken(null); } catch (error) { setFailed(error); } };
  return (
    <Page title="Profile">
      <div className="grid gap-4 md:grid-cols-2">
        <Panel title="About you">
          <form onSubmit={form.onSubmit} className="grid gap-4">
            {form.problem}{saved && <Notice tone="good">Your name is saved.</Notice>}
            <Input label="Full name" name="full_name" defaultValue={user.full_name} autoComplete="name" required error={form.fields.full_name} />
            <p className="text-soft">{user.email}</p>
            <div><Button type="submit" look="primary" busy={form.busy}>Save</Button></div>
          </form>
        </Panel>
        <Preferences />
        <Panel title="Sessions"><p>Signs you out on every device, including this one.</p>{failed ? <Notice tone="bad">{explain(failed)}</Notice> : null}<div><Button look="danger" onClick={() => void everywhere()}>Sign out everywhere</Button></div></Panel>
      </div>
    </Page>
  );
}

function Preferences() {
  const cache = useQueryClient();
  const [error, setError] = useState<unknown>();
  const query = useQuery({ queryKey: ["preferences"], queryFn: () => data(api.GET("/api/v1/notification-preferences", {})) });
  async function change(index: number, enabled: boolean) {
    setError(undefined);
    const items = (query.data?.items ?? []).map((p, i) => (i === index ? { ...p, enabled } : p));
    try { cache.setQueryData(["preferences"], await data(api.PUT("/api/v1/notification-preferences", { body: { items } }))); } catch (failure) { setError(failure); }
  }
  return (
    <Panel title="Notifications">
      {error ? <Notice tone="bad">{explain(error)}</Notice> : null}
      <View query={query}>{(d) => <ul className="grid gap-1">{d.items.map((p, i) => <li key={p.category + p.channel}><label className="flex min-h-11 items-center gap-3"><input type="checkbox" className="size-5 accent-(--accent)" checked={p.enabled} onChange={(e) => void change(i, e.target.checked)} />{words(p.category)} by {p.channel === "EMAIL" ? "email" : "message here"}</label></li>)}</ul>}</View>
    </Panel>
  );
}
