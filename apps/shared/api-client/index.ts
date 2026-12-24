import createClient from "openapi-fetch";
import { authorised } from "@shared/auth/session.ts";
import type { components as Account, paths as AccountPaths } from "./generated/account.ts";
import type { components as Identity, paths as IdentityPaths } from "./generated/identity.ts";
import type { components as Ledger, paths as LedgerPaths } from "./generated/ledger.ts";
import type { components as Notification, paths as NotificationPaths } from "./generated/notification.ts";
import type { components as Reconciliation, paths as ReconciliationPaths } from "./generated/reconciliation.ts";
import type { components as Reporting, paths as ReportingPaths } from "./generated/reporting.ts";
import type { components as Risk, paths as RiskPaths } from "./generated/risk.ts";
import type { components as Transaction, paths as TransactionPaths } from "./generated/transaction.ts";

export type Schemas = {
  Account: Account["schemas"]["Account"];
  LimitApproval: Account["schemas"]["LimitApproval"];
  User: Identity["schemas"]["User"];
  Balance: Ledger["schemas"]["Balance"];
  Journal: Ledger["schemas"]["Journal"];
  Notification: Notification["schemas"]["Notification"];
  Run: Reconciliation["schemas"]["Run"];
  Discrepancy: Reconciliation["schemas"]["Discrepancy"];
  AuditRecord: Reporting["schemas"]["AuditRecord"];
  DeadLetter: Reporting["schemas"]["DeadLetter"];
  Metrics: Reporting["schemas"]["Metrics"];
  AnalyticsSeries: Reporting["schemas"]["AnalyticsSeries"];
  DataQuality: Reporting["schemas"]["DataQuality"];
  Report: Reporting["schemas"]["Report"];
  Review: Risk["schemas"]["Review"];
  Models: Risk["schemas"]["Models"];
  Transaction: Transaction["schemas"]["Transaction"];
  TransactionDetail: Transaction["schemas"]["TransactionDetail"];
  ApprovalRequest: Transaction["schemas"]["ApprovalRequest"];
};

type Paths = AccountPaths & IdentityPaths & LedgerPaths & NotificationPaths & ReconciliationPaths & ReportingPaths & RiskPaths & TransactionPaths;

/** The server understood the request and refused it, or could not answer in time (`status` 0: nobody knows). */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly correlationId?: string,
    readonly fields: Record<string, string> = {},
  ) {
    super(message);
  }
  /** The outcome is unknown or the server is busy: the same request may be repeated with the same key. */
  get unclear(): boolean {
    return this.status === 0 || this.status === 429 || this.status >= 500;
  }
}

export const api = createClient<Paths>({ baseUrl: globalThis.location?.origin ?? "", fetch: authorised });

function problem(status: number, body: unknown): ApiError {
  const p = (body ?? {}) as { code?: string; title?: string; detail?: string; correlation_id?: string; errors?: { field?: string; message?: string }[] };
  const fields = Object.fromEntries((p.errors ?? []).filter((e) => e.field).map((e) => [String(e.field).split(".").at(-1), e.message ?? "Check this value"]));
  return new ApiError(status, p.code ?? "UNKNOWN", p.detail ?? p.title ?? "The request failed", p.correlation_id, fields);
}

/** Turns an answer of the client into its data, or into an `ApiError`. */
export async function data<T>(answer: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  let result: Awaited<typeof answer>;
  try {
    result = await answer;
  } catch {
    throw new ApiError(0, "NETWORK", "The server cannot be reached");
  }
  if (!result.response.ok) throw problem(result.response.status, result.error);
  return result.data as T;
}
