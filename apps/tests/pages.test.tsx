import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { Session } from "@shared/auth/index.tsx";
import { setToken } from "@shared/auth/session.ts";
import { Bars, ceiling } from "@shared/ui/analytics.tsx";
import { Approval } from "@shared/ui/staff.tsx";
import { prepare } from "../customer-dashboard/src/features/intent.ts";
import { SendMoney } from "../customer-dashboard/src/routes/send.tsx";

const [ME, SOURCE, TARGET] = [`usr_${"1".repeat(32)}`, `acc_${"a".repeat(32)}`, `acc_${"b".repeat(32)}`];
const user = (roles: string[]) => ({ id: ME, email: "ana@example.test", full_name: "Ana", status: "ACTIVE", roles, version: 1, created_at: "2026-01-01T00:00:00Z" });
const account = { id: SOURCE, owner_id: ME, account_number: "100000000001", type: "CHECKING", currency: "USD", status: "ACTIVE", display_name: "Main", per_transfer_limit: "5000.00", daily_limit: "9000.00", version: 1, created_at: "2026-01-01T00:00:00Z" };
let roles = ["CUSTOMER"];
let onSend: (request: Request) => Promise<Response>;
const answer = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeAll(() => {
  // jsdom has no modal dialogs
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
});
beforeEach(() => {
  sessionStorage.clear();
  setToken(null);
  roles = ["CUSTOMER"];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const request = typeof input === "string" ? new Request(new URL(input, location.href), { method: "POST" }) : (input as Request);
    const path = new URL(request.url).pathname.replace("/api/v1", "");
    if (path === "/auth/refresh") return answer(200, { access_token: "t" });
    if (path === "/users/me") return answer(200, user(roles));
    if (path === "/accounts") return answer(200, { items: [account], next_cursor: null });
    if (path === "/accounts/lookup") return answer(200, { account_id: TARGET, masked_name: "B** S***", currency: "USD" });
    if (path.endsWith("/balance")) return answer(200, { account_id: SOURCE, currency: "USD", posted: "100.00", held: "0.00", available: "100.00", version: 1, as_of: "2026-01-01T00:00:00Z" });
    if (path === "/transactions") return onSend(request);
    return answer(404, { code: "NOT_FOUND", title: "Not found" });
  });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const show = (page: ReactNode, allowed: ("CUSTOMER" | "FINANCE")[] = ["CUSTOMER"]) =>
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter initialEntries={["/send"]}><Session roles={allowed}><Routes><Route path="/send" element={page} /><Route path="/transactions/:id" element={<p>Status page</p>} /></Routes></Session></MemoryRouter></QueryClientProvider>);

test("a transfer from the form to its status, with a double click", async () => {
  const keys: (string | null)[] = [];
  onSend = async (request) => { keys.push(request.headers.get("Idempotency-Key")); await new Promise((r) => setTimeout(r, 30)); return answer(202, { id: "txn_1" }); };
  const person = userEvent.setup();
  show(<SendMoney />);
  await person.type(await screen.findByLabelText("Recipient's account number"), "1000 0000 0002");
  await person.type(screen.getByLabelText("Amount in US dollars"), "5000.01");
  await person.click(screen.getByRole("button", { name: "Continue" }));
  expect(await screen.findByText("The limit for one transfer is $5,000.00.")).toBeTruthy();
  await person.clear(screen.getByLabelText("Amount in US dollars"));
  await person.type(screen.getByLabelText("Amount in US dollars"), "25.5");
  await person.click(screen.getByRole("button", { name: "Continue" }));
  await person.dblClick(await screen.findByRole("button", { name: "Send $25.50" }));
  await screen.findByText("Status page");
  expect(keys).toHaveLength(1);
  expect(sessionStorage.getItem("dtps.transfer")).toBeNull();
});

test("after a reload in the middle, the same transfer goes on and cannot be changed", async () => {
  const intent = prepare(ME, { source: SOURCE, destination: TARGET, recipient: "B***, 100000000002", amount: "5.00", description: "" });
  sessionStorage.setItem("dtps.transfer", JSON.stringify({ ...intent, attempted: true }));
  let finish = (_: Response) => {};
  const keys: (string | null)[] = [];
  onSend = (request) => { keys.push(request.headers.get("Idempotency-Key")); return new Promise((r) => { finish = r; }); };
  show(<SendMoney />);
  expect(await screen.findByText(/We are checking your transfer/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Change" })).toBeNull();
  await waitFor(() => expect(keys).toEqual([intent.key]));
  finish(answer(202, { id: "txn_1" }));
  await screen.findByText("Status page");
});

test("another role gets no view, and a maker gets no decision", async () => {
  show(<p>Secret view</p>, ["FINANCE"]);
  expect(await screen.findByRole("heading", { name: "No access" })).toBeTruthy();
  expect(screen.queryByText("Secret view")).toBeNull();
  cleanup();
  roles = ["FINANCE"];
  const item = { id: "apr_1", status: "PENDING" as const, reason: "Test", expires_at: "2026-01-02T00:00:00Z", created_at: "2026-01-01T00:00:00Z", kind: "REVERSAL" as const, details: {}, decided_by: null, decision_note: null, transaction_id: null };
  show(<><Approval item={{ ...item, requested_by: ME }} title="Mine" facts={[]} decide={async () => {}} /><Approval item={{ ...item, requested_by: `usr_${"2".repeat(32)}` }} title="Theirs" facts={[]} decide={async () => {}} /></>, ["FINANCE"]);
  expect(await screen.findByText(/Somebody else must decide/)).toBeTruthy();
  expect(screen.getAllByRole("button", { name: "Approve" })).toHaveLength(1);
});

test("a chart says its highest value, shows a gap for missing data and ends at a round number", async () => {
  const point = (hour: string, latency_p95_ms: number | null) => ({ at: `2026-01-01T${hour}:00:00Z`, created: 1, completed: 1, rejected: 0, failed: 0, completed_value: "1.00", latency_p95_ms });
  const { container } = render(<Bars title="Speed" points={[point("10", 300), point("11", null), point("12", 700)]} value={(p) => p.latency_p95_ms} show={(n) => `${n} ms`} />);
  expect(screen.getByRole("img").getAttribute("aria-label")).toMatch(/^Speed\. Highest: 700 ms at /);
  expect([...container.querySelectorAll<HTMLElement>("[style]")].map((bar) => bar.style.height)).toEqual(["30%", "0%", "70%"]);
  expect([0, 0.3, 7, 10, 11, 480, 501].map(ceiling)).toEqual([1, 0.5, 10, 10, 20, 500, 1000]);
});
