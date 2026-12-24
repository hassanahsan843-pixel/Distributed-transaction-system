import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, type FormEvent, type ReactNode, useContext, useEffect, useState } from "react";
import { api, ApiError, data, type Schemas } from "@shared/api-client/index.ts";
import { Button, explain, Input, Notice, Page } from "@shared/ui/index.tsx";
import { onSignedOut, refresh, setToken } from "./session.ts";

type User = Schemas["User"];
const Me = createContext<{ user: User; signOut: () => Promise<void> } | null>(null);

export function useMe() {
  const me = useContext(Me);
  if (!me) throw new Error("used outside of a session");
  return me;
}
export const useRole = (...roles: User["roles"][number][]) => useMe().user.roles.some((r) => roles.includes(r));

/** Shows its children to a signed-in user with one of the roles. The server checks every request again. */
export function Session({ roles, links, children }: { roles: User["roles"][number][]; links?: ReactNode; children: ReactNode }) {
  const cache = useQueryClient();
  const [state, setState] = useState<"starting" | "in" | "out" | "unknown">("starting");
  const start = () => {
    setState("starting");
    refresh().then((ok) => setState(ok ? "in" : "out"), () => setState("unknown"));
  };
  useEffect(start, []);
  useEffect(() => onSignedOut(() => { cache.clear(); setState("out"); }), [cache]);
  const me = useQuery({ queryKey: ["me"], queryFn: () => data(api.GET("/api/v1/users/me", {})), enabled: state === "in" });

  async function signOut() {
    try { await data(api.POST("/api/v1/auth/logout", {})); } catch (error) { if (!(error instanceof ApiError) || error.status !== 401) throw error; }
    sessionStorage.clear();
    setToken(null);
  }

  if (state === "out") return <Alone><SignIn links={links} onDone={() => setState("in")} /></Alone>;
  if (state === "unknown" || (me.error && !me.data)) return <Alone><Notice tone="bad"><p>{explain(me.error ?? new ApiError(0, "", ""))}</p><Button onClick={() => (state === "in" ? void me.refetch() : start())}>Try again</Button></Notice></Alone>;
  if (!me.data) return <Alone><p role="status">Loading…</p></Alone>;
  if (!me.data.roles.some((r) => roles.includes(r)))
    return <Alone><Page title="No access"><p>{me.data.email} does not have a role for this application.</p><div><Button onClick={() => void signOut()}>Sign in as someone else</Button></div></Page></Alone>;
  return <Me value={{ user: me.data, signOut }}>{children}</Me>;
}

export function Alone({ children }: { children: ReactNode }) {
  return <main className="mx-auto grid min-h-dvh w-full max-w-md content-center gap-6 px-4 py-10"><p className="font-display text-2xl text-accent">DTPS</p>{children}</main>;
}

/** Runs the request of a form once at a time and shows what the server says about each field. */
/** With `clear`, a form that succeeded becomes empty, so that nobody submits it twice by accident. */
export function useForm(submit: (values: Record<string, string>) => Promise<unknown>, { clear = false } = {}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | string>();
  const fields = error instanceof ApiError ? error.fields : {};
  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const element = event.currentTarget;
    const values = Object.fromEntries([...new FormData(element)].map(([k, v]) => [k, String(v)]));
    setBusy(true);
    setError(undefined);
    try { await submit(values); if (clear) element.reset(); } catch (failure) { setError(failure instanceof ApiError ? failure : failure instanceof Error ? failure.message : explain(failure)); } finally { setBusy(false); }
  }
  const message = error ? (typeof error === "string" ? error : Object.keys(fields).length ? "Check the marked fields." : explain(error)) : undefined;
  return { busy, fields, onSubmit: (e: FormEvent<HTMLFormElement>) => void onSubmit(e), problem: message ? <Notice tone="bad">{message}</Notice> : null };
}

function SignIn({ links, onDone }: { links: ReactNode; onDone: () => void }) {
  const form = useForm(async ({ email = "", password = "" }) => {
    try {
      const answer = await data(api.POST("/api/v1/auth/login", { body: { email, password } }));
      setToken(answer.access_token);
    } catch (error) {
      if (error instanceof ApiError && error.status === 429) throw new Error("Too many attempts. Wait a minute, then try again.");
      throw error;
    }
    onDone();
  });
  return (
    <Page title="Sign in">
      <form onSubmit={form.onSubmit} className="grid gap-4">
        {form.problem}
        <Input label="Email" name="email" type="email" autoComplete="username" required error={form.fields.email} />
        <Input label="Password" name="password" type="password" autoComplete="current-password" required error={form.fields.password} />
        <Button type="submit" look="primary" busy={form.busy}>Sign in</Button>
      </form>
      {links}
    </Page>
  );
}
