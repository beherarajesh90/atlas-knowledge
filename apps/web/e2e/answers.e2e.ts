import { expect, test } from "@playwright/test";
import { ask, newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";
const QUESTION = "Who do I page if the primary oncall engineer does not answer?";

test("an employee gets a cited answer, and losing access removes it", async ({ browser }) => {
  const emma = await newSession(browser, "emma", WORKSPACE);

  // 1. Emma can read the oncall runbook, so the answer cites it.
  await ask(emma, QUESTION);
  const source = emma.getByRole("button", { name: /^Source 1: .*oncall/i });
  await expect(source).toBeVisible();
  await source.click();
  const viewer = emma.getByRole("complementary", { name: /^Document: .*oncall/i });
  await expect(viewer.locator("mark").first()).toContainText(/10 minutes/i);
  await viewer.getByRole("button", { name: "Close document" }).click();
  await expect(viewer).toHaveCount(0);

  // 2. A knowledge manager takes the runbook away from her in the real sharing panel.
  const kim = await newSession(browser, "kim", WORKSPACE);
  await open(kim, "Documents");
  await kim.getByRole("button", { name: /eng-oncall-runbook/i }).first().click();
  const panel = kim.getByRole("complementary", { name: /Details for eng-oncall-runbook/i });
  const stop = panel.getByRole("button", { name: /Stop sharing with .*emma/i });
  const save = panel.getByRole("button", { name: "Save sharing" });

  await stop.click();
  await save.click();
  await expect(stop).toHaveCount(0);
  try {
    // 3. Emma asks again straight away, with no waiting or retrying. Access is checked against the
    //    database on every request, so the revoke must hold on the very next question even if the
    //    search index has not caught up yet.
    await ask(emma, QUESTION);
    await expect(emma.getByRole("button", { name: /^Source \d+: .*oncall/i })).toHaveCount(0);
    await expect(emma.getByText(/does not acknowledge within 10 minutes/i)).toHaveCount(0);
  } finally {
    // Put the sharing back so the test can run again against the same stack, but only if it was
    // really taken away (otherwise "Add" is disabled as a duplicate).
    if ((await stop.count()) === 0) {
      const option = panel.getByLabel("Share with").locator("option", { hasText: /emma/i });
      await panel.getByLabel("Share with").selectOption((await option.getAttribute("value")) ?? "");
      await panel.getByRole("button", { name: "Add", exact: true }).click();
      await save.click();
      await expect(stop).toBeVisible();
    }
  }
});
