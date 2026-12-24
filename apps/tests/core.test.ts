import { beforeEach, expect, test, vi } from "vitest";
import { api, data } from "@shared/api-client/index.ts";
import { setToken } from "@shared/auth/session.ts";
import { cents, formatMoney, parseMoney } from "@shared/money/index.ts";
import { current, forget, prepare, send } from "../customer-dashboard/src/features/intent.ts";

const draft = { source: `acc_${"a".repeat(32)}`, destination: `acc_${"b".repeat(32)}`, recipient: "B***", amount: "12.30", description: "" };
const answer = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const now = () => Promise.resolve();

beforeEach(() => { sessionStorage.clear(); setToken(null); vi.restoreAllMocks(); });

test("money keeps every cent", () => {
  expect(formatMoney("9007199254740993.01")).toBe("$9,007,199,254,740,993.01");
  expect(formatMoney("-0.10")).toBe("-$0.10");
  expect(["1", "1,234.5", " $20 ", "0.01"].map(parseMoney)).toEqual(["1.00", "1234.50", "20.00", "0.01"]);
  expect(["", "0", "0.00", "-1", "1.234", "1e3", "1,2", "01", "abc", "1.", "NaN"].map(parseMoney)).toEqual(Array(11).fill(null));
  expect(cents("90071992547409.93")).toBe(9007199254740993n);
});

test("the key survives a reload and changes with the values", () => {
  const first = prepare("usr_1", draft);
  expect(prepare("usr_1", { ...draft }).key).toBe(first.key);
  expect(prepare("usr_1", { ...draft, amount: "12.31" }).key).not.toBe(first.key);
  expect(current("usr_2")).toBeNull();
});

test("an unclear answer is repeated with the same key, and a double click is one request", async () => {
  const keys: (string | null)[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (request) => {
    keys.push((request as Request).headers.get("Idempotency-Key"));
    if (keys.length === 1) throw new TypeError("network");
    return keys.length === 2 ? answer(503, { code: "UNAVAILABLE" }) : answer(202, { id: "txn_1", status: "PENDING" });
  });
  const intent = prepare("usr_1", draft);
  const unclear = vi.fn(() => expect(current("usr_1")).toMatchObject({ key: intent.key, attempted: true }));
  const [a, b] = await Promise.all([send(api, intent, unclear, now), send(api, intent, unclear, now)]);
  expect([a.id, b.id]).toEqual(["txn_1", "txn_1"]);
  expect(keys).toEqual([intent.key, intent.key, intent.key]);
  expect(unclear).toHaveBeenCalledTimes(2);
  expect(current("usr_1")?.transaction).toBe("txn_1");
  forget();
});

test("a definite refusal ends the intention, an expired session does not", async () => {
  const mock = vi.spyOn(globalThis, "fetch").mockImplementation(async () => answer(401, { code: "UNAUTHORIZED" }));
  await expect(send(api, prepare("usr_1", draft), () => {}, now)).rejects.toMatchObject({ status: 401 });
  expect(current("usr_1")).not.toBeNull();
  mock.mockImplementation(async () => answer(422, { code: "VALIDATION", title: "Check", errors: [{ field: "amount", code: "x", message: "Too large" }] }));
  await expect(send(api, prepare("usr_1", draft), () => {}, now)).rejects.toMatchObject({ fields: { amount: "Too large" } });
  expect(current("usr_1")).toBeNull();
});

test("requests that fail together refresh the session once and are repeated", async () => {
  setToken("old");
  const seen: string[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (request) => {
    if (typeof request === "string") { seen.push("refresh"); return answer(200, { access_token: "new" }); }
    const given = (request as Request).headers.get("Authorization") ?? "";
    seen.push(given);
    return given === "Bearer new" ? answer(200, { items: [], next_cursor: null }) : answer(401, {});
  });
  await Promise.all([data(api.GET("/api/v1/accounts", {})), data(api.GET("/api/v1/notifications", {}))]);
  expect(seen.filter((s) => s === "refresh")).toHaveLength(1);
  expect(seen.filter((s) => s === "Bearer new")).toHaveLength(2);
});
