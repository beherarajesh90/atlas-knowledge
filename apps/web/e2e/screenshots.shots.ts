import { expect, test, type Page } from "@playwright/test";
import { newSession, open } from "./helpers";

// Run with: npm run screenshots   (needs the seeded demo, the real model and `npm run dev`)
const OUT = "../../docs/screenshots";
const WORKSPACE = "Northwind Demo";
const QUESTION = "Who do I page if the primary on-call engineer does not answer?";

/** Take the picture once nothing on the page is still loading. */
async function shot(page: Page, name: string) {
  await page.waitForLoadState("networkidle");
  await expect(page.getByRole("status", { name: "Loading" })).toHaveCount(0);
  await expect(page.getByText(/^(Opening|Loading)/)).toHaveCount(0);
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${OUT}/${name}.png` });
}

async function ask(page: Page, question: string) {
  await open(page, "Ask");
  await page.getByRole("button", { name: "New question" }).click();
  await page.getByLabel("Your question").fill(question);
  await page.getByLabel("Your question").press("Enter");
  await expect(page.getByRole("status").filter({ hasText: "Answer ready" })).toBeAttached();
  await expect(page.getByRole("heading", { level: 2, name: question })).toBeVisible();
}

test("sign-in page", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Continue with single sign-on" })).toBeVisible();
  await shot(page, "01-sign-in");
});

test("a cited answer, and the same question from someone without access", async ({ browser }) => {
  const emma = await newSession(browser, "emma", WORKSPACE);
  await ask(emma, QUESTION);
  await emma.getByRole("button", { name: /^Source 1: /i }).click();
  await expect(emma.getByRole("complementary", { name: /^Document: / })).toBeVisible();
  await shot(emma, "02-answer-with-source");

  const eve = await newSession(browser, "eve", WORKSPACE);
  await ask(eve, QUESTION);
  await shot(eve, "03-no-access-no-answer");
});

test("sharing and people", async ({ browser }) => {
  const kim = await newSession(browser, "kim", WORKSPACE);
  await open(kim, "Documents");
  await kim.getByRole("button", { name: /eng-oncall-runbook/i }).first().click();
  await expect(kim.getByRole("complementary", { name: /Details for eng-oncall-runbook/i })).toBeVisible();
  await shot(kim, "04-documents-and-sharing");

  const alice = await newSession(browser, "alice", WORKSPACE);
  await open(alice, "Groups");
  await alice.getByRole("button", { name: /Engineering/ }).click();
  await expect(alice.getByText("emma@atlas.demo").first()).toBeVisible();
  await shot(alice, "05-groups");
  await open(alice, "Usage");
  await expect(alice.getByRole("heading", { level: 1, name: "Usage" })).toBeVisible();
  await shot(alice, "06-usage");
  await open(alice, "Settings");
  await expect(alice.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  await shot(alice, "07-settings");

  const audrey = await newSession(browser, "audrey", WORKSPACE);
  await open(audrey, "Audit log");
  await expect(audrey.getByRole("heading", { level: 1, name: /audit/i })).toBeVisible();
  await shot(audrey, "08-audit-log");
});

test("comparing two evaluation runs, and the phone layout", async ({ browser }) => {
  const alice = await newSession(browser, "alice", "Atlas Eval v3");
  await open(alice, "Quality");
  await expect(alice.getByRole("heading", { name: "Compare two runs" })).toBeVisible();
  await expect(alice.getByText("What changed in the setup")).toBeVisible();
  // A run that did worse as the baseline makes the comparison worth looking at.
  const baseline = alice.getByLabel("Baseline");
  const weak = baseline.locator("option", { hasText: /glm-4.7-flash/ }).first();
  await baseline.selectOption((await weak.getAttribute("value")) ?? "");
  await expect(alice.getByText("What changed in the setup")).toBeVisible();
  await alice.getByRole("heading", { name: "What changed in the setup" }).scrollIntoViewIfNeeded();
  await alice.mouse.wheel(0, 380);
  await shot(alice, "09-quality-compare");

  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const phone = await context.newPage();
  const { signIn } = await import("./helpers");
  await signIn(phone, "emma", WORKSPACE);
  await open(phone, "Ask").catch(() => undefined);
  await shot(phone, "10-phone");
});
