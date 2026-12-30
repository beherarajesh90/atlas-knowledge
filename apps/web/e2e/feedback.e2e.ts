import { expect, test, type Page } from "@playwright/test";
import { ask, newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";

test.use({ actionTimeout: 20_000 });

async function setCollecting(page: Page, on: boolean) {
  await open(page, "Settings");
  const box = page.getByLabel("Collect questions Atlas couldn't answer");
  await expect(box).toBeVisible();
  if ((await box.isChecked()) === on) return;
  await box.setChecked(on);
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByText("Saved.", { exact: true })).toBeVisible();
}

test("an unanswered question and a shared report reach the curators, and can become test cases", async ({ browser }) => {
  test.setTimeout(180_000);
  // The first word makes CI's fake model refuse. The rest differ on every run, so this run's
  // question isn't grouped with an earlier one.
  const stamp = Date.now();
  const unknown = `atlasnoanswer quixom${stamp} vrenna${stamp} zorblat${stamp}?`;
  const alice = await newSession(browser, "alice", WORKSPACE);
  await setCollecting(alice, true);
  const emma = await newSession(browser, "emma", WORKSPACE);
  const kim = await newSession(browser, "kim", WORKSPACE);
  let finished = false;
  try {
    // Emma is told before sending, and the question is kept without her name.
    await open(emma, "Ask");
    await emma.getByRole("button", { name: "New question" }).click();
    await expect(emma.getByText("Questions Atlas can't answer are shared with your curators.")).toBeVisible();
    await ask(emma, unknown);
    await expect(emma.getByText("I couldn't find an answer").last()).toBeVisible();
    await open(kim, "Quality");
    await kim.getByRole("tab", { name: "Unanswered" }).click();
    const gap = kim.getByRole("listitem").filter({ hasText: unknown }).first();
    await expect(gap).toBeVisible();
    await expect(kim.getByRole("main")).not.toContainText("emma@");

    // A thumbs down with the box ticked shares that one answer.
    const question = "Meals while travelling are reimbursed up to how much per day?";
    await ask(emma, question);
    await emma.getByRole("button", { name: "Poor answer" }).click();
    await emma.getByLabel("Share this question and answer with the curators so they can fix it").check();
    await emma.getByRole("button", { name: "Send" }).click();
    await expect(emma.getByText("your rating is saved")).toBeVisible();
    await kim.getByRole("tab", { name: "Shared reports" }).click();
    const report = kim.getByRole("listitem").filter({ hasText: question }).first();
    await expect(report).toBeVisible();
    await report.getByRole("button", { name: "Make a test case" }).click();
    const dialog = kim.getByRole("dialog", { name: "Make a test case" });
    await dialog.getByLabel("Question").fill("Daily meal limit when travelling?");
    await dialog.getByLabel("The answer must contain").fill("per day");
    // Ticked already only if the curator can read everything behind the answer, and search can
    // bring in chat from a channel she isn't in.
    await dialog.getByRole("checkbox", { name: "finance-expenses.md", exact: true }).check();
    await dialog.getByRole("button", { name: "Save test case" }).click();
    await expect(kim.getByText("Saved. It is listed under Test cases.")).toBeVisible();

    // Emma takes the rating back, and the copy goes; the reworded case stays.
    await emma.getByRole("button", { name: "Poor answer" }).click();
    await expect(emma.getByText("your rating is saved")).toHaveCount(0);
    await kim.getByRole("tab", { name: "Test cases" }).click();
    await expect(kim.getByRole("cell", { name: "Daily meal limit when travelling?" }).first()).toBeVisible();
    await kim.reload(); // the list was fetched a moment ago and would be shown again as it was
    await open(kim, "Quality");
    await kim.getByRole("tab", { name: "Shared reports" }).click();
    await expect(kim.getByText("Loading shared reports")).toHaveCount(0);
    await expect(kim.getByRole("listitem").filter({ hasText: question })).toHaveCount(0);
    finished = true;
  } finally {
    try {
      await kim.keyboard.press("Escape");
      await open(kim, "Quality");
      await kim.getByRole("tab", { name: "Test cases" }).click();
      const made = kim.getByRole("button", { name: "Delete test case: Daily meal limit when travelling?" });
      await expect(kim.getByText("Loading test cases")).toHaveCount(0);
      for (let left = await made.count(); left > 0; left--) {
        await made.first().click();
        await expect(made).toHaveCount(left - 1);
      }
      await setCollecting(alice, false);
    } catch (err) {
      if (finished) throw err;
      console.log(`cleanup failed: ${String(err).split("\n")[0]}`);
    }
  }
});
