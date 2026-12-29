import { expect, test } from "@playwright/test";
import { newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";

test.use({ actionTimeout: 20_000 });

// The only test that runs a purge against the real object storage and search engine.
test("a document deleted and purged at once leaves nothing behind, and there is a record of it", async ({ browser }) => {
  test.setTimeout(180_000);
  const name = `purge-check-${Date.now()}`;
  const kim = await newSession(browser, "kim", WORKSPACE);
  await open(kim, "Documents");
  await kim.getByLabel("File", { exact: true }).setInputFiles("e2e/fixtures/purge-check.md");
  await kim.getByLabel(/^Title/).fill(name);
  const uploaded = kim.waitForResponse((r) => r.url().endsWith("/documents/upload") && r.status() === 202);
  await kim.getByRole("button", { name: "Upload", exact: true }).click();
  const { document_id: id } = (await (await uploaded).json()) as { document_id: string };
  await kim.getByRole("button", { name }).first().click();
  const panel = kim.getByRole("complementary", { name: new RegExp(`Details for ${name}`) });
  await expect(panel.getByText("Current", { exact: true })).toBeVisible({ timeout: 90_000 });

  await panel.getByRole("button", { name: "Delete document" }).click();
  await panel.getByLabel("Also remove its files and text now").check();
  await panel.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(kim.getByRole("button", { name })).toHaveCount(0);

  const alice = await newSession(browser, "alice", WORKSPACE);
  await expect(async () => {
    await open(alice, "Documents");
    await open(alice, "Deletion");
    await alice.reload();
    const record = alice.getByRole("row").filter({ hasText: id.slice(0, 8) });
    await expect(record.getByText("Nothing found")).toBeVisible({ timeout: 4000 });
  }).toPass({ timeout: 90_000, intervals: [3000] });
});
