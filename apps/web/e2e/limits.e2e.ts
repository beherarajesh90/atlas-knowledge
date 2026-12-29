import { expect, test } from "@playwright/test";
import { newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";

test.use({ actionTimeout: 20_000 });

test("a manager sees a personal data hint, and the audit log can be downloaded", async ({ browser }) => {
  test.setTimeout(180_000);
  const name = `contacts-${Date.now()}`;
  const kim = await newSession(browser, "kim", WORKSPACE);
  await open(kim, "Documents");
  await kim.getByLabel("File", { exact: true }).setInputFiles("e2e/fixtures/contacts.md");
  await kim.getByLabel(/^Title/).fill(name);
  await kim.getByRole("button", { name: "Upload", exact: true }).click();
  await kim.getByRole("button", { name }).first().click();
  const panel = kim.getByRole("complementary", { name: new RegExp(`Details for ${name}`) });
  await expect(panel.getByText("Current", { exact: true })).toBeVisible({ timeout: 90_000 });
  // The hint arrives with the document, so look again once it has been read.
  await kim.reload();
  await kim.getByRole("button", { name }).first().click();
  await expect(panel.getByText(/1 e-mail address, 1 phone number/)).toBeVisible();

  const alice = await newSession(browser, "alice", WORKSPACE);
  await open(alice, "Audit log");
  const download = alice.waitForEvent("download");
  await alice.getByRole("button", { name: "Download as CSV" }).click();
  expect((await download).suggestedFilename()).toBe("atlas-audit.csv");
});
