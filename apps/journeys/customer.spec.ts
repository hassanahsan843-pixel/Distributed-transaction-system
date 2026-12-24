import { expect, type Page, test } from "@playwright/test";
import { accessible, enter, fillTransfer, SITE, world } from "./support.ts";

const word = () => `m${Date.now()}${Math.floor(Math.random() * 1000)}`;
async function count(page: Page, message: string) {
  await page.getByRole("link", { name: "Activity" }).click();
  await expect(page.getByRole("table")).toBeVisible();
  return page.getByRole("row").filter({ hasText: message }).count();
}

test("UC-03 and UC-04: a double click sends once, and the status arrives", async ({ browser }) => {
  const page = await enter(browser, "ana", "customer");
  const message = word();
  await fillTransfer(page, "12.34", message);
  await accessible(page);
  await page.getByRole("button", { name: "Send $12.34" }).dblclick();
  await expect(page.getByRole("status").getByText("Completed")).toBeVisible();
  await accessible(page);
  expect(await count(page, message)).toBe(1);
});

test("the network is lost after the request arrived: one transfer", async ({ browser }) => {
  const page = await enter(browser, "ana", "customer");
  const message = word();
  await fillTransfer(page, "1.11", message);
  let lost = 0;
  await page.route("**/api/v1/transactions", async (route) => {
    if (route.request().method() !== "POST" || lost >= 2) return route.continue();
    lost++;
    await route.fetch(); // the server has it
    await route.abort("connectionreset"); // but nobody hears the answer
  });
  await page.getByRole("button", { name: "Send $1.11" }).click();
  await expect(page.getByText(/We are checking your transfer/)).toBeVisible();
  await expect(page.getByRole("status").getByText("Completed")).toBeVisible();
  expect(lost).toBe(2);
  expect(await count(page, message)).toBe(1);
});

test("a reload during sending: one transfer", async ({ browser }) => {
  const page = await enter(browser, "ana", "customer");
  const message = word();
  await fillTransfer(page, "2.22", message);
  let first = true;
  await page.route("**/api/v1/transactions", async (route) => {
    if (route.request().method() !== "POST" || !first) return route.continue();
    first = false;
    await route.fetch();
    await page.evaluate(() => document.title = "arrived"); // and the answer never comes
  });
  await page.getByRole("button", { name: "Send $2.22" }).click();
  await expect(page).toHaveTitle("arrived");
  await page.reload();
  await expect(page.getByRole("status").getByText("Completed")).toBeVisible();
  expect(await count(page, message)).toBe(1);
});

test("UC-05: a refusal says why", async ({ browser }) => {
  const page = await enter(browser, "ben", "customer");
  await page.getByRole("link", { name: "Send money" }).click();
  await page.getByLabel("Recipient's account number").fill(world.numbers.ana);
  await page.getByLabel("Amount in US dollars").fill("4000");
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Send $4,000.00" }).click();
  await expect(page.getByText("There was not enough money in the account.")).toBeVisible();
});

test("UC-02 and UC-11: open an account, read history, messages and a statement", async ({ browser }) => {
  const page = await enter(browser, "ben", "customer");
  const name = word();
  await page.getByRole("button", { name: "Open another account" }).click();
  await page.getByLabel("Name").fill(name);
  await page.getByRole("button", { name: "Open the account" }).click();
  const card = page.getByRole("article").filter({ hasText: name });
  await expect(card.getByText("Active")).toBeVisible();
  await expect(card.getByText("$0.00")).toBeVisible();
  await accessible(page);
  await page.goto(`${SITE.customer}/accounts/${world.accounts.ben}`); // a new page renews the session by its cookie
  await expect(page.getByRole("table").getByText("$10.00").first()).toBeVisible();
  await page.getByRole("button", { name: "Create statement" }).click();
  const link = page.getByRole("link", { name: "Download the statement" });
  await expect(link).toBeVisible({ timeout: 30_000 });
  await accessible(page);
  const [download] = await Promise.all([page.waitForEvent("download"), link.click()]);
  expect(download.suggestedFilename()).toMatch(/\.pdf$/);
  for (const [to, title] of [["Messages", "Messages"], ["Profile", "Profile"]] as const) {
    await page.getByRole("link", { name: to }).click();
    await expect(page.getByRole("heading", { name: title, level: 1 })).toBeVisible();
    await accessible(page);
  }
});

test("UC-01: registration and entry pages", async ({ page }) => {
  await page.goto(SITE.customer);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await accessible(page);
  await page.getByRole("link", { name: "Open an account" }).click();
  await page.getByLabel("Full name").fill("New Person");
  await page.getByLabel("Email").fill(`${word()}@example.test`);
  await page.getByLabel("Password").fill("violet-Harbour-93-lamp");
  await accessible(page);
  await page.getByRole("button", { name: "Register" }).click();
  await expect(page.getByRole("heading", { name: "Check your email" })).toBeVisible();
  await page.goto(`${SITE.customer}/verify-email#token=not-a-real-token-but-long-enough-to-be-sent`);
  await expect(page).not.toHaveURL(/token/);
  await page.getByRole("button", { name: "Confirm" }).click();
  await expect(page.getByRole("alert")).toHaveText("This link is not valid any more. Ask for a new one.");
  await accessible(page);
});

test("UC-01: the link of the email opens the way to the first sign-in", async ({ page }) => {
  await page.goto(`${SITE.customer}/verify-email#token=${world.eve.token}`);
  await page.getByRole("button", { name: "Confirm" }).click();
  await page.getByRole("link", { name: "Sign in" }).first().click();
  await page.getByLabel("Email").fill(world.eve.email);
  await page.getByLabel("Password").fill(world.eve.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Accounts", level: 1 })).toBeVisible();
});

test("the keyboard is enough to send money", async ({ browser }) => {
  const page = await enter(browser, "ana", "customer", "/send");
  await expect(page.getByLabel("Recipient's account number")).toBeVisible();
  const until = async (name: string) => {
    for (let i = 0; i < 40; i++) {
      await page.keyboard.press("Tab");
      const found = await page.evaluate(() => { const e = document.activeElement as HTMLInputElement | null; return e?.labels?.[0]?.textContent ?? e?.textContent ?? ""; });
      if (found === name) {
        expect(await page.evaluate(() => getComputedStyle(document.activeElement as Element).outlineStyle)).not.toBe("none");
        return;
      }
    }
    throw new Error(`${name} cannot be reached`);
  };
  await until("Recipient's account number");
  await page.keyboard.type(world.numbers.ben);
  await until("Amount in US dollars");
  await page.keyboard.type("3.33");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Check and send" })).toBeFocused();
  await until("Send $3.33");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("status").getByText("Completed")).toBeVisible();
});
