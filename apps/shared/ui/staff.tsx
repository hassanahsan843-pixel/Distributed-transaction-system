import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { useSearchParams } from "react-router";
import type { Schemas } from "@shared/api-client/index.ts";
import { useMe } from "@shared/auth/index.tsx";
import { formatTime } from "@shared/money/index.ts";
import { Button, Facts, Input, Panel, ReasonDialog, Status } from "./index.tsx";

/** A button that opens a summary, asks for a reason and then loads everything again. */
export function Act({ name, title, summary, danger, run }: { name: string; title: string; summary: ReactNode; danger?: boolean; run: (reason: string) => Promise<unknown> }) {
  const cache = useQueryClient();
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button look={danger ? "danger" : "plain"} onClick={() => setOpen(true)}>{name}</Button>
      <ReasonDialog open={open} title={title} summary={summary} action={name} danger={danger ?? false} onClose={() => setOpen(false)} onConfirm={async (reason) => { await run(reason); await cache.invalidateQueries(); }} />
    </>
  );
}

/** Two people decide (BR-14). The maker sees why the buttons are missing. The server refuses them as well. */
export function Approval({ item, title, facts, decide }: { item: Schemas["ApprovalRequest"] | Schemas["LimitApproval"]; title: string; facts: [string, ReactNode][]; decide: (approve: boolean, reason: string) => Promise<unknown> }) {
  const { user } = useMe();
  const mine = item.requested_by === user.id;
  return (
    <Panel title={title}>
      <Facts items={[...facts, ["Reason", item.reason], ["Requested by", mine ? "You" : <Id key="i" value={item.requested_by} />], ["Requested", formatTime(item.created_at)], ["Decide before", formatTime(item.expires_at)], ["Status", <Status key="s" value={item.status} />]]} />
      {item.status === "PENDING" && (mine ? <p className="text-soft">Somebody else must decide, because you requested it.</p> : (
        <div className="flex flex-wrap gap-2">
          <Act name="Approve" title={`Approve: ${title}`} summary={<Facts items={facts} />} run={(r) => decide(true, r)} />
          <Act name="Reject" danger title={`Reject: ${title}`} summary={<Facts items={facts} />} run={(r) => decide(false, r)} />
        </div>
      ))}
    </Panel>
  );
}

export const Id = ({ value }: { value: string | null | undefined }) => <span className="font-mono text-sm break-all">{value ?? "–"}</span>;

/** Search fields that live in the address, so that a search can be shared and reloaded. */
export function useFilters() {
  const [params, setParams] = useSearchParams();
  const get = (name: string) => params.get(name) ?? "";
  const set = (values: Record<string, string>) => setParams(Object.fromEntries(Object.entries({ ...Object.fromEntries(params), ...values }).filter(([, v]) => v)));
  return { get, set };
}

export function Search({ label, name, hint }: { label: string; name: string; hint?: string }) {
  const { get, set } = useFilters();
  return (
    <form className="grid max-w-xl grid-cols-[1fr_auto] items-end gap-2" onSubmit={(e) => { e.preventDefault(); set({ [name]: String(new FormData(e.currentTarget).get(name)).trim() }); }}>
      <Input key={get(name)} label={label} name={name} defaultValue={get(name)} autoComplete="off" {...(hint ? { hint } : {})} />
      <Button type="submit">Search</Button>
    </form>
  );
}
