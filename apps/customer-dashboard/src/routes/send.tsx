import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { api, ApiError, data } from "@shared/api-client/index.ts";
import { useForm, useMe } from "@shared/auth/index.tsx";
import { cents, formatMoney, parseMoney } from "@shared/money/index.ts";
import { Button, explain, Facts, Input, Money, Notice, Page, Panel, Select, View } from "@shared/ui/index.tsx";
import { current, type Draft, forget, type Intent, prepare, send } from "../features/intent.ts";
import { useAccounts, useBalance } from "./accounts.tsx";

/** Recipient and amount, confirm, status. A reload during the confirmation comes back to it with the same key. */
export function SendMoney() {
  const { user } = useMe();
  const navigate = useNavigate();
  const [intent, setIntent] = useState<Intent | null>(() => current(user.id));
  const [draft, setDraft] = useState<Draft>();
  // The answer arrived, but the page was closed before it could show the status
  useEffect(() => {
    if (intent?.transaction) { forget(); void navigate(`/transactions/${intent.transaction}`, { replace: true }); }
  }, [intent, navigate]);
  if (intent && !intent.transaction) return <Confirm intent={intent} onChange={() => { setDraft(intent); setIntent(null); }} />;
  return <Details draft={draft} onReady={(d) => setIntent(prepare(user.id, d))} />;
}

function Details({ draft, onReady }: { draft: Draft | undefined; onReady: (draft: Draft) => void }) {
  const accounts = useAccounts();
  const [source, setSource] = useState(draft?.source ?? "");
  const active = accounts.data?.items.filter((a) => a.status === "ACTIVE") ?? [];
  const chosen = active.find((a) => a.id === source) ?? active[0];
  const balance = useBalance(chosen?.id ?? "", !!chosen);
  const form = useForm(async ({ number = "", amount = "", description = "" }) => {
    const wrong = (field: string, message: string) => new ApiError(422, "CHECK", message, undefined, { [field]: message });
    const digits = number.replace(/\s/g, "");
    if (!/^\d{12}$/.test(digits)) throw wrong("account_number", "An account number has 12 digits.");
    const value = parseMoney(amount);
    if (!value) throw wrong("amount", "Enter an amount like 25.00.");
    if (!chosen) return;
    if (cents(value) > cents(chosen.per_transfer_limit)) throw wrong("amount", `The limit for one transfer is ${formatMoney(chosen.per_transfer_limit)}.`);
    if (digits === chosen.account_number) throw wrong("account_number", "Choose an account other than the one you pay from.");
    let recipient;
    try { recipient = await data(api.POST("/api/v1/accounts/lookup", { body: { account_number: digits } })); }
    catch (error) { if (error instanceof ApiError && error.status === 404) throw wrong("account_number", "There is no account with this number."); throw error; }
    onReady({ source: chosen.id, destination: recipient.account_id, recipient: `${recipient.masked_name}, ${digits}`, amount: value, description: description.trim() });
  });
  return (
    <Page title="Send money">
      <View query={{ ...accounts, data: accounts.data && active }} isEmpty={(a) => a.length === 0} empty="You need an active account to send money.">
        {(rows) => (
          <form onSubmit={form.onSubmit} className="grid max-w-lg gap-5" noValidate>
            {form.problem}
            <Select label="From" value={chosen?.id} onChange={(e) => setSource(e.target.value)} {...(balance.data ? { hint: `${formatMoney(balance.data.available)} available` } : {})}>{rows.map((a) => <option key={a.id} value={a.id}>{a.display_name} ({a.account_number})</option>)}</Select>
            <Input label="Recipient's account number" name="number" inputMode="numeric" autoComplete="off" defaultValue={draft?.recipient.split(", ").at(-1)} error={form.fields.account_number} />
            <Input label="Amount in US dollars" name="amount" inputMode="decimal" autoComplete="off" defaultValue={draft?.amount} error={form.fields.amount} />
            <Input label="Message (optional)" name="description" maxLength={140} autoComplete="off" defaultValue={draft?.description} error={form.fields.description} />
            <div><Button type="submit" look="primary" busy={form.busy}>Continue</Button></div>
          </form>
        )}
      </View>
    </Page>
  );
}

function Confirm({ intent, onChange }: { intent: Intent; onChange: () => void }) {
  const navigate = useNavigate();
  const cache = useQueryClient();
  const accounts = useAccounts();
  const [state, setState] = useState<"ready" | "sending" | "checking">(intent.attempted ? "checking" : "ready");
  const [attempted, setAttempted] = useState(intent.attempted ?? false);
  const [error, setError] = useState<unknown>();
  const shown = useRef(true);
  useEffect(() => { shown.current = true; return () => { shown.current = false; }; }, []);
  async function go() {
    setState(attempted ? "checking" : "sending");
    setAttempted(true);
    setError(undefined);
    try {
      const sent = await send(api, intent, () => setState("checking"));
      void cache.invalidateQueries();
      if (shown.current) { forget(); void navigate(`/transactions/${sent.id}`, { replace: true }); }
    } catch (failure) { setError(failure); setState("ready"); }
  }
  // A reload interrupted it. Nobody knows whether it arrived, so it goes on with the same key
  useEffect(() => { if (intent.attempted) void go(); }, []);
  const refused = error instanceof ApiError && error.status !== 401;
  return (
    <Page title="Check and send">
      <Panel>
        <Money value={intent.amount} large />
        <Facts items={[["From", accounts.data?.items.find((a) => a.id === intent.source)?.display_name ?? "Your account"], ["To", intent.recipient], ...(intent.description ? [["Message", intent.description] as [string, string]] : [])]} />
        <div role="status">{state === "checking" ? "We are checking your transfer. Keep this page open. It will be sent only once." : state === "sending" ? "Sending…" : ""}</div>
        {error ? <Notice tone="bad">{explain(error)}</Notice> : null}
        <div className="flex flex-wrap gap-2">
          {!refused && <Button look="primary" busy={state !== "ready"} onClick={() => void go()}>Send {formatMoney(intent.amount)}</Button>}
          {state === "ready" && (!attempted || refused) && <Button onClick={() => { onChange(); }}>Change</Button>}
        </div>
      </Panel>
    </Page>
  );
}
