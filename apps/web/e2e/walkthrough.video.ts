import { expect, test, type Page } from "@playwright/test";
import { open, signIn } from "./helpers";

// Records a short tour as a video. Run with: npm run walkthrough
// It needs the seeded demo, the real answer model and `npm run dev`. Not part of CI.
const WORKSPACE = "Northwind Demo";
const QUESTION = "Who do I page if the primary on-call engineer does not answer?";

const pause = (page: Page) => page.waitForTimeout(2500); // long enough to read

async function ask(page: Page) {
  await open(page, "Ask");
  await page.getByRole("button", { name: "New question" }).click();
  await page.getByLabel("Your question").pressSequentially(QUESTION, { delay: 30 });
  await page.getByLabel("Your question").press("Enter");
  await expect(page.getByRole("status").filter({ hasText: "Answer ready" })).toBeAttached();
  await expect(page.getByRole("heading", { level: 2, name: QUESTION })).toBeVisible();
  await pause(page);
}

async function signOut(page: Page) {
  await page.context().clearCookies();
  await page.evaluate(() => sessionStorage.clear());
}

test("a tour", async ({ page }) => {
  // Emma may read the on-call runbook: a cited answer, with the passage marked.
  await signIn(page, "emma", WORKSPACE);
  await ask(page);
  await page.getByRole("button", { name: /^Source 1: /i }).click();
  await expect(page.getByRole("complementary", { name: /^Document: / })).toBeVisible();
  await pause(page);

  // Eve may not: the same question finds nothing.
  await signOut(page);
  await signIn(page, "eve", WORKSPACE);
  await ask(page);

  // The knowledge manager decides who reads what.
  await signOut(page);
  await signIn(page, "kim", WORKSPACE);
  await open(page, "Documents");
  await page.getByRole("button", { name: /eng-oncall-runbook/i }).first().click();
  await expect(page.getByRole("complementary", { name: /Details for eng-oncall-runbook/i })).toBeVisible();
  await pause(page);

  // Admins see usage without reading anyone's chats, and auditors see the log.
  await signOut(page);
  await signIn(page, "alice", WORKSPACE);
  await open(page, "Usage");
  await pause(page);
  await signOut(page);
  await signIn(page, "audrey", WORKSPACE);
  await open(page, "Audit log");
  await pause(page);
});
