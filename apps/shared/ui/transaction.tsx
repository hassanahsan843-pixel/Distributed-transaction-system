import type { Schemas } from "@shared/api-client/index.ts";

export const FINAL = ["COMPLETED", "REVERSED", "REJECTED", "FAILED", "CANCELLED", "EXPIRED"];
const REASONS: Record<string, string> = {
  INSUFFICIENT_FUNDS: "There was not enough money in the account.",
  ACCOUNT_NOT_ACTIVE: "The account is not active.",
  DESTINATION_UNAVAILABLE: "The recipient's account cannot receive money.",
  CURRENCY_MISMATCH: "The accounts have different currencies.",
  LIMIT_EXCEEDED: "It was above a limit of the account.",
  RISK_REJECTED: "It was refused by a security check.",
  REVIEW_REJECTED: "It was refused after a review.",
  REVIEW_TIMEOUT: "The review was not finished in time.",
  DEPENDENCY_UNAVAILABLE: "A service was not available.",
  HOLD_EXPIRED: "It took too long, and the held money was released.",
  LEDGER_REJECTED: "The booking was refused.",
  NOT_STARTED_IN_TIME: "It could not be started in time.",
  CANCELLED_BY_CUSTOMER: "Cancelled by the customer.",
  CANCELLED_BY_ADMIN: "Cancelled by the bank.",
};
export const reasonOf = (code: string | null | undefined) => (code ? (REASONS[code] ?? code) : null);

/** Every second for 10 seconds, then every 5, until the end. `opened` is when the page was opened. */
export const pollEvery = (opened: number) => (query: { state: { data?: Schemas["TransactionDetail"] | undefined } }) =>
  query.state.data && FINAL.includes(query.state.data.status) ? (false as const) : Date.now() - opened < 10_000 ? 1000 : 5000;
