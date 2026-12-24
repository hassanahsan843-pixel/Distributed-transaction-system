import AxeBuilder from "@axe-core/playwright";
import { type Browser, expect, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";

type Name = "admin" | "admin2" | "finance" | "finance2" | "risk" | "auditor" | "operator" | "ana" | "ben" | "cleo" | "dora";
export const world = JSON.parse(readFileSync("/run/people.json", "utf-8")) as {
  people: Record<Name, { email: string; password: string; id: string }>;
  eve: { email: string; password: string; token: string };
  discrepancy: string;
  accounts: Record<"ana" | "ben" | "cleo" | "dora", string>;
  numbers: Record<"ana" | "ben" | "cleo" | "dora", string>;
};
const PORT = 8080;
export const SITE = { customer: `http://localhost:${PORT}`, admin: `http://admin.localhost:${PORT}`, operations: `http://operations.localhost:${PORT}` };

/** One person may sign in 5 times a minute, so the tests share the work between Ana and Cleo. A browser of its own for each person. Errors of the page or refused content fail the test. */
export async function enter(browser: Browser, name: Name, site: keyof typeof SITE, path = "/"): Promise<Page> {
  const page = await (await browser.newContext()).newPage();
  page.on("pageerror", (error) => { throw error; });
  page.on("console", (m) => { if (/Content Security Policy/.test(m.text())) throw new Error(m.text()); });
  await page.goto(SITE[site] + path);
  await page.getByLabel("Email").fill(world.people[name].email);
  await page.getByLabel("Password").fill(world.people[name].password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("button", { name: "Sign out" }).or(page.getByRole("heading", { name: "No access" }))).toBeVisible();
  return page;
}

/** WCAG 2.2 A and AA, in the light and the dark theme, and without scrolling sideways on 320 pixels (1.4.10). */
export async function accessible(page: Page): Promise<void> {
  await expect(page.getByText("Loading…")).toHaveCount(0);
  const size = page.viewportSize();
  await page.setViewportSize({ width: 320, height: 640 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth), `${page.url()} is too wide for a phone`).toBeLessThanOrEqual(320);
  await page.screenshot({ path: `/tmp/pages/phone${new URL(page.url()).pathname.replace(/[a-z]{3}_[0-9a-f]{32}/, "one").replaceAll("/", "-")}-${new URL(page.url()).host.split(/[.:]/)[0]}.png` });
  if (size) await page.setViewportSize(size);
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
    const name = `${new URL(page.url()).host.split(/[.:]/)[0]}${new URL(page.url()).pathname.replace(/[a-z]{3}_[0-9a-f]{32}/, "one").replaceAll("/", "-")}`;
    await page.screenshot({ path: `/tmp/pages/${name}-${colorScheme}-${Date.now()}.png`, fullPage: true });
    expect(violations.map((v) => `${page.url()} ${colorScheme} ${v.id}: ${v.nodes.map((n) => n.target).join(" ")}`)).toEqual([]);
  }
}

export async function fillTransfer(page: Page, amount: string, message: string): Promise<void> {
  await page.getByRole("link", { name: "Send money" }).click();
  await page.getByLabel("Recipient's account number").fill(world.numbers.ben);
  await page.getByLabel("Amount in US dollars").fill(amount);
  await page.getByLabel("Message (optional)").fill(message);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("heading", { name: "Check and send" })).toBeVisible();
}

export async function decide(page: Page, action: string, reason: string): Promise<void> {
  await page.getByRole("dialog").getByLabel("Reason").fill(reason);
  await page.getByRole("dialog").getByRole("button", { name: action }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
}
