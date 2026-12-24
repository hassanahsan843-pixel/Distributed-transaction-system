import { useState } from "react";
import { Link } from "react-router";
import { api, ApiError, data } from "@shared/api-client/index.ts";
import { useForm } from "@shared/auth/index.tsx";
import { Button, Input, Notice, Page } from "@shared/ui/index.tsx";

const toSignIn = <Link className="underline" to="/">Sign in</Link>;

function badLink(error: unknown): never {
  // The form has no field for the token, so an error about it needs words of its own
  throw error instanceof ApiError && (error.status === 400 || "token" in error.fields) ? new Error("This link is not valid any more. Ask for a new one.") : error;
}

/** The link carries the token after `#`, which browsers never send to a server. It leaves the address bar at once. */
function useToken() {
  return useState(() => {
    const token = new URLSearchParams(location.hash.slice(1)).get("token") ?? "";
    if (token) history.replaceState(null, "", location.pathname);
    return token;
  })[0];
}

export function Register() {
  const [sent, setSent] = useState(false);
  const form = useForm(async ({ email = "", full_name = "", password = "" }) => {
    await data(api.POST("/api/v1/users", { body: { email, full_name, password } }));
    setSent(true);
  });
  if (sent) return <Page title="Check your email"><p>Open the link that we sent you within 24 hours. Then you can sign in.</p>{toSignIn}</Page>;
  return (
    <Page title="Open an account">
      <form onSubmit={form.onSubmit} className="grid gap-4">
        {form.problem}
        <Input label="Full name" name="full_name" autoComplete="name" required error={form.fields.full_name} />
        <Input label="Email" name="email" type="email" autoComplete="email" required error={form.fields.email} />
        <Input label="Password" hint="At least 12 characters." name="password" type="password" autoComplete="new-password" minLength={12} required error={form.fields.password} />
        <Button type="submit" look="primary" busy={form.busy}>Register</Button>
      </form>
      {toSignIn}
    </Page>
  );
}

export function Verify() {
  const token = useToken();
  const [done, setDone] = useState(false);
  const [sent, setSent] = useState(false);
  const form = useForm(async () => { await data(api.POST("/api/v1/auth/verify-email", { body: { token } })).catch(badLink); setDone(true); });
  const again = useForm(async ({ email = "" }) => { await data(api.POST("/api/v1/auth/resend-verification", { body: { email } })); setSent(true); });
  if (done) return <Page title="Address confirmed"><p>You can sign in now.</p>{toSignIn}</Page>;
  return (
    <Page title="Confirm your address">
      {token ? <form onSubmit={form.onSubmit} className="grid gap-4">{form.problem}<Button type="submit" look="primary" busy={form.busy}>Confirm</Button></form> : <p>This link is not complete. Ask for a new one.</p>}
      <form onSubmit={again.onSubmit} className="grid gap-4 border-t border-rule pt-6">
        {again.problem}
        {sent && <Notice tone="good">If the address needs confirming, a new link is on its way.</Notice>}
        <Input label="Email" name="email" type="email" autoComplete="email" required error={again.fields.email} />
        <Button type="submit" busy={again.busy}>Send a new link</Button>
      </form>
    </Page>
  );
}

export function Forgot() {
  const [sent, setSent] = useState(false);
  const form = useForm(async ({ email = "" }) => { await data(api.POST("/api/v1/auth/password-reset", { body: { email } })); setSent(true); });
  if (sent) return <Page title="Check your email"><p>If there is an account with this address, a link is on its way. It works for 30 minutes.</p>{toSignIn}</Page>;
  return (
    <Page title="Forgot your password?">
      <form onSubmit={form.onSubmit} className="grid gap-4">
        {form.problem}
        <Input label="Email" name="email" type="email" autoComplete="email" required error={form.fields.email} />
        <Button type="submit" look="primary" busy={form.busy}>Send a link</Button>
      </form>
      {toSignIn}
    </Page>
  );
}

export function Reset() {
  const token = useToken();
  const [done, setDone] = useState(false);
  const form = useForm(async ({ new_password = "" }) => { await data(api.POST("/api/v1/auth/password-reset/confirm", { body: { token, new_password } })).catch(badLink); setDone(true); });
  if (done) return <Page title="Password changed"><p>You were signed out everywhere. Sign in with the new password.</p>{toSignIn}</Page>;
  if (!token) return <Page title="This link is not complete"><Link className="underline" to="/forgot-password">Ask for a new one</Link></Page>;
  return (
    <Page title="Set a new password">
      <form onSubmit={form.onSubmit} className="grid gap-4">
        {form.problem}
        <Input label="New password" hint="At least 12 characters." name="new_password" type="password" autoComplete="new-password" minLength={12} required error={form.fields.new_password} />
        <Button type="submit" look="primary" busy={form.busy}>Change password</Button>
      </form>
    </Page>
  );
}
