import { expect, test } from "@playwright/test";
import { accessible, decide, enter, fillTransfer, SITE, world } from "./support.ts";

test("UC-07: one person requests a reversal, another approves it", async ({ browser }) => {
  const cleo = await enter(browser, "cleo", "customer");
  await fillTransfer(cleo, "7.77", "To reverse");
  await cleo.getByRole("button", { name: "Send $7.77" }).click();
  await expect(cleo.getByRole("status").getByText("Completed")).toBeVisible();
  const path = new URL(cleo.url()).pathname;
  const maker = await enter(browser, "finance", "operations", path);
  await maker.getByRole("button", { name: "Request a reversal" }).click();
  await accessible(maker);
  await decide(maker, "Request a reversal", "Sent to the wrong person");
  await maker.getByRole("link", { name: "Approvals" }).click();
  const panel = (page: typeof maker) => page.locator("section").filter({ hasText: path.split("/").at(-1) as string });
  await expect(panel(maker).getByText(/Somebody else must decide/)).toBeVisible();
  const checker = await enter(browser, "finance2", "operations", "/approvals");
  await panel(checker).getByRole("button", { name: "Approve" }).click();
  await decide(checker, "Approve", "Confirmed by phone");
  // The page of a completed transfer does not ask again by itself, and the reversal takes a moment
  await expect(async () => {
    await cleo.reload();
    await expect(cleo.getByRole("status").getByText("Reversed")).toBeVisible({ timeout: 2000 });
  }).toPass({ timeout: 20_000 });
});

test("UC-06: an analyst approves a transfer that was stopped", async ({ browser }) => {
  const cleo = await enter(browser, "cleo", "customer");
  await fillTransfer(cleo, "3000", "Large");
  await cleo.getByRole("button", { name: "Send $3,000.00" }).click();
  await expect(cleo.getByText(/We are reviewing this transfer/)).toBeVisible();
  const id = new URL(cleo.url()).pathname.split("/").at(-1) as string;
  const risk = await enter(browser, "risk", "operations");
  await risk.getByRole("row").filter({ hasText: id }).getByRole("link").click();
  await expect(risk.getByRole("heading", { name: "Why it was stopped" })).toBeVisible();
  await accessible(risk);
  await risk.getByRole("button", { name: "Approve" }).click();
  await decide(risk, "Approve", "Called the customer");
  await expect(cleo.getByRole("status").getByText("Completed")).toBeVisible();
});

test("an analyst sees the models and what a change would do", async ({ browser }) => {
  test.setTimeout(150_000);
  // Other journeys send transfers at the same time, so nothing is activated here. tests/e2e/test_models.py does that
  const page = await enter(browser, "risk", "operations");
  await page.getByRole("link", { name: "Risk models" }).click();
  const model = page.locator("section").filter({ has: page.getByText("Quality (PR-AUC)") }).first();
  await expect(model.getByText("Passed", { exact: true })).toBeVisible({ timeout: 90_000 });
  await accessible(page);
  await model.getByRole("button", { name: "Activate" }).click();
  await expect(page.getByRole("dialog").getByText(/takes part in every decision/)).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "Go back" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("UC-08 and UC-09: ledger, reconciliation and booking", async ({ browser }) => {
  const page = await enter(browser, "finance", "operations");
  await expect(page.getByText("✓ Balanced")).toBeVisible();
  await page.getByLabel("Entries of an account (ID)").fill(world.accounts.ana);
  await page.getByLabel("Entries of an account (ID)").press("Enter");
  await expect(page.getByRole("region", { name: "Entries" })).toBeVisible();
  await accessible(page);
  await page.getByRole("link", { name: "Reconciliation" }).click();
  await page.getByRole("button", { name: "Compare all records now" }).click();
  await expect(page.getByRole("row").filter({ hasText: "Manual" }).first().getByText("Passed")).toBeVisible({ timeout: 40_000 });
  await accessible(page);
  await page.getByRole("link", { name: "Deposits and adjustments" }).click();
  const deposit = page.locator("section").filter({ has: page.getByRole("heading", { name: "Deposit" }) });
  await deposit.getByLabel("Account ID").fill(world.accounts.ben);
  await deposit.getByLabel("Amount in USD").fill("5");
  await deposit.getByLabel("Reference of the incoming payment").fill(`browser-${Date.now()}`);
  await deposit.getByLabel("Reason").fill("Browser test");
  await deposit.getByRole("button", { name: "Book deposit" }).click();
  await expect(deposit.getByRole("link", { name: "The deposit is booked. Show it" })).toBeVisible();
  await expect(deposit.getByLabel("Amount in USD")).toHaveValue("");
  await accessible(page);
  for (const name of ["Discrepancies", "Reports", "Transactions"]) {
    await page.getByRole("link", { name, exact: true }).click();
    await expect(page.getByRole("heading", { name, level: 1 })).toBeVisible();
    await accessible(page);
  }
});

test("UC-10: a suspended account sends nothing, its owner is told, and the user can be suspended too", async ({ browser }) => {
  const dora = await enter(browser, "dora", "customer");
  await fillTransfer(dora, "5", "Before the suspension was known");
  const page = await enter(browser, "admin", "admin", `/accounts/${world.accounts.dora}`);
  await page.getByRole("button", { name: "Suspend" }).click();
  await decide(page, "Suspend", "Reported as stolen");
  await expect(page.getByRole("button", { name: "Reactivate" })).toBeVisible();
  await expect(page.getByText("Suspended").first()).toBeVisible();
  await dora.getByRole("button", { name: "Send $5.00" }).click();
  await expect(dora.getByText("The account is not active.")).toBeVisible();
  await expect(async () => {
    await dora.goto(`${SITE.customer}/messages`);
    await expect(dora.getByText(/suspended/i).first()).toBeVisible({ timeout: 3000 });
  }).toPass();
  await page.goto(`${SITE.admin}/users/${world.people.dora.id}`);
  await page.getByRole("button", { name: "Suspend" }).click();
  await decide(page, "Suspend", "Reported as stolen");
  await expect(page.getByRole("button", { name: "Reactivate" })).toBeVisible();
  await dora.reload();
  await expect(dora.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

test("UC-09: a difference is investigated and resolved, with notes", async ({ browser }) => {
  const page = await enter(browser, "finance2", "operations", "/discrepancies");
  const panel = page.locator("section").filter({ hasText: world.discrepancy });
  await panel.getByRole("button", { name: "Investigate" }).click();
  await decide(page, "Investigate", "Comparing with the bank file");
  await expect(panel).toHaveCount(0);
  await page.getByLabel("Status").selectOption("INVESTIGATING");
  await expect(panel.getByText("Comparing with the bank file")).toBeVisible();
  await accessible(page);
  await panel.getByRole("button", { name: "Resolve" }).click();
  await decide(page, "Resolve", "Invented for a test");
  await page.getByLabel("Status").selectOption("RESOLVED");
  await expect(panel.getByText("Invented for a test")).toBeVisible();
});

test("UC-10: an administrator changes limits with a second person", async ({ browser }) => {
  const page = await enter(browser, "admin", "admin");
  await page.getByLabel("Email").fill(world.people.auditor.email);
  await page.getByRole("button", { name: "Search" }).click();
  await accessible(page);
  await page.getByRole("table").getByRole("link").first().click();
  await expect(page.getByRole("heading", { name: "Roles" })).toBeVisible();
  await accessible(page);
  await page.goto(`${SITE.admin}/accounts/${world.accounts.ben}`);
  await page.getByLabel("Limit per transfer in USD").fill("20000");
  await page.getByLabel("Limit per day in USD").fill("40000");
  await page.getByLabel("Reason").fill("Business customer");
  await page.getByRole("button", { name: "Change limits" }).click();
  await expect(page.getByText("Another administrator must approve")).toBeVisible();
  await accessible(page);
  const second = await enter(browser, "admin2", "admin", "/approvals");
  await second.locator("section").filter({ hasText: world.accounts.ben }).getByRole("button", { name: "Approve" }).click();
  await decide(second, "Approve", "Documents checked");
  await page.reload();
  await expect(page.getByText("$20,000.00").first()).toBeVisible();
});

test("each role sees its own views, and the API refuses the others", async ({ browser }) => {
  const auditor = await enter(browser, "auditor", "admin", "/audit");
  await expect(auditor.getByRole("table")).toBeVisible();
  await expect(auditor.getByRole("link", { name: "Users" })).toHaveCount(0);
  await accessible(auditor);
  const operator = await enter(browser, "operator", "operations", "/monitoring");
  await expect(operator.getByRole("heading", { name: "Monitoring" })).toBeVisible();
  await expect(operator.getByText("Completed transactions per second")).toBeVisible();
  await accessible(operator);
  await operator.getByRole("link", { name: "Analytics" }).click();
  await expect(operator.getByRole("img", { name: /^Transactions per hour. Highest: / })).toBeVisible({ timeout: 15_000 });
  await operator.getByText("All values as a table").click();
  await expect(operator.getByRole("table")).toBeVisible();
  await accessible(operator);
  await expect(operator.getByRole("link", { name: "Ledger" })).toHaveCount(0);
  await operator.goto(`${SITE.operations}/ledger`);
  await expect(operator.getByRole("heading", { name: "Page not found" })).toBeVisible();
  const cleo = await enter(browser, "cleo", "admin");
  await expect(cleo.getByRole("heading", { name: "No access" })).toBeVisible();
  const status = await cleo.evaluate(async () => {
    const { access_token } = await (await fetch("/api/v1/auth/refresh", { method: "POST" })).json();
    const get = async (path: string) => (await fetch(path, { headers: { Authorization: `Bearer ${access_token}` } })).status;
    return [await get("/api/v1/admin/users"), await get("/api/v1/ledger/trial-balance"), await get("/api/v1/risk/reviews"), await get("/api/v1/ops/metrics"), await get("/api/v1/audit"), await get("/api/v1/analytics/summary")];
  });
  expect(status).toEqual([403, 403, 403, 403, 403, 403]);
});

test("security headers and paths that must not exist", async ({ request, browser }) => {
  for (const site of Object.values(SITE)) {
    // Only browsers always know names that end in .localhost
    const answer = await request.get(SITE.customer, { headers: { Host: new URL(site).host } });
    expect(await answer.text()).toContain(`<title>${{ localhost: "DTPS", admin: "DTPS Admin", operations: "DTPS Operations" }[new URL(site).hostname.split(".")[0] as string]}`);
    const headers = answer.headers();
    expect(headers["content-security-policy"]).toContain("script-src 'self'");
    expect(headers["content-security-policy"]).not.toContain("unsafe");
    expect(headers["content-security-policy"]).toContain("frame-ancestors 'none'");
    expect([headers["x-content-type-options"], headers["cache-control"], headers["referrer-policy"]]).toEqual(["nosniff", "no-cache", "no-referrer"]);
  }
  for (const path of ["/internal/v1/holds", "/api/v2/users", "/api", "/.well-known/jwks.json", "/dtps-reports", "/assets/none.js"]) expect((await request.get(SITE.customer + path)).status()).toBe(404);
  expect((await request.post(SITE.customer)).status()).toBe(404);
  const page = await enter(browser, "cleo", "customer");
  const cookies = await page.context().cookies();
  expect(cookies.map((c) => [c.name, c.httpOnly, c.secure, c.sameSite])).toEqual([["dtps_refresh", true, true, "Strict"]]);
  expect(await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }]))).toBe("[{},{}]");
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});
