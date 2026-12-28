import { expect, test, type Page } from "@playwright/test";
import { newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";
const DOCUMENT = "finance-expenses";

// A step that cannot find its control should fail there, not at the end of the whole test.
test.use({ actionTimeout: 20_000 });

async function openDetails(page: Page) {
  await open(page, "Documents");
  await page.getByRole("button", { name: new RegExp(`^${DOCUMENT}$`, "i") }).click();
  return page.getByRole("complementary", { name: new RegExp(`Details for ${DOCUMENT}`, "i") });
}

async function setReviewDate(page: Page, date: string) {
  const panel = await openDetails(page);
  const field = panel.getByLabel("Review by");
  if ((await field.inputValue()) === date) return panel; // nothing to save
  await field.fill(date);
  await panel.getByRole("button", { name: "Save date" }).click();
  await expect(panel.getByRole("button", { name: "Save date" })).toBeDisabled();
  return panel;
}

async function withdraw(page: Page, question: string) {
  await open(page, "Certified");
  await expect(page.getByRole("status", { name: "Loading" })).toHaveCount(0);
  const entry = page.getByRole("listitem").filter({ hasText: question });
  if (await entry.count()) {
    await entry.getByRole("button", { name: "Withdraw" }).click();
    await entry.getByRole("button", { name: "Withdraw it" }).click();
    await expect(entry).toHaveCount(0);
  }
}

async function send(page: Page, question: string) {
  await open(page, "Ask");
  await page.getByRole("button", { name: "New question" }).click();
  await page.getByLabel("Your question").fill(question);
  await page.getByLabel("Your question").press("Enter");
  await expect(page.getByRole("heading", { level: 2, name: question })).toBeVisible();
}

test("a certified answer is served, can be skipped, and stops when its source is overdue", async ({ browser }) => {
  test.setTimeout(180_000);
  const question = "Meals while travelling are reimbursed up to how much per day?";
  const checked = `Checked by finance, ${Date.now()}: the daily meal limit is in the policy [1].`;
  const kim = await newSession(browser, "kim", WORKSPACE);

  let finished = false;
  try {
    await withdraw(kim, question); // left over from a run that was cut short
    // Kim asks about one document everyone can read, so everyone can read what gets certified.
    const panel = await openDetails(kim);
    await panel.getByRole("button", { name: "Ask about this document" }).click();
    await kim.getByLabel("Your question").fill(question);
    await kim.getByLabel("Your question").press("Enter");
    await expect(kim.getByRole("heading", { level: 2, name: question })).toBeVisible();
    await kim.getByRole("button", { name: "Certify" }).click();
    const dialog = kim.getByRole("dialog", { name: "Certify this answer" });
    await expect(dialog.getByRole("listitem").filter({ hasText: DOCUMENT })).toBeVisible();
    await dialog.getByLabel("Answer").fill(checked);
    await dialog.getByRole("button", { name: "Certify", exact: true }).click();
    await expect(kim.getByText("Certified. Anyone who can read")).toBeVisible();

    const emma = await newSession(browser, "emma", WORKSPACE);
    await send(emma, question);
    const thread = emma.getByRole("region", { name: "Conversation" });
    await expect(thread.getByText(/Verified by /)).toBeVisible();
    await expect(thread.getByText(checked.slice(0, checked.indexOf(" [1]")))).toBeVisible();
    await expect(thread.getByRole("button", { name: "Certify" })).toHaveCount(0);

    await thread.getByRole("button", { name: "Ask the model instead" }).click();
    await expect(thread.getByText("Atlas", { exact: true })).toHaveCount(2);
    await expect(emma.getByRole("status").filter({ hasText: "Answer ready" })).toBeAttached();
    await expect(thread.getByText(/Verified by /)).toHaveCount(1);

    // A source past its review date takes the answer out of service and says so where it was given.
    const overdue = await setReviewDate(kim, "2020-01-01");
    await expect(overdue.getByText("Review overdue")).toBeVisible();
    await open(kim, "Certified");
    const entry = kim.getByRole("listitem").filter({ hasText: question });
    await expect(entry.getByText("Needs review")).toBeVisible();
    await expect(entry.getByText("A review date has passed.")).toBeVisible();
    await emma.reload();
    await expect(thread.getByText("This was a verified answer.")).toBeVisible();
    await send(emma, question);
    await expect(thread.getByText(/Verified by /)).toHaveCount(0);
    finished = true;
  } finally {
    // Later tests ask the same question and expect the model, and the document as it was.
    // After a failure, a cleanup error must not replace the one that matters.
    try {
      await kim.keyboard.press("Escape"); // an open dialog would block the navigation
      await setReviewDate(kim, "");
      await withdraw(kim, question);
    } catch (err) {
      if (finished) throw err;
      console.log(`cleanup failed: ${String(err).split("\n")[0]}`);
    }
  }
});
