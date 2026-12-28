import { expect, test, type Page } from "@playwright/test";
import { newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";

const detailsOf = (page: Page, title: string) =>
  page.getByRole("complementary", { name: new RegExp(`Details for ${title}`, "i") });

async function openDetails(page: Page, title: string) {
  await open(page, "Documents");
  await page.getByRole("button", { name: new RegExp(`^${title}$`, "i") }).click();
  return detailsOf(page, title);
}

async function choose(page: Page, collection: string) {
  await page.getByRole("button", { name: "All documents", exact: true }).click();
  // Wherever the control sits, the list opens on screen.
  await expect(page.getByLabel("Find a collection or document")).toBeInViewport({ ratio: 1 });
  await page.getByRole("checkbox", { name: new RegExp(collection) }).check();
  await page.keyboard.press("Escape");
}

async function remove(page: Page, collection: string) {
  await open(page, "Documents");
  await page.getByRole("button", { name: "Manage collections" }).click();
  const dialog = page.getByRole("dialog", { name: "Collections" });
  await dialog.getByRole("button", { name: `Delete ${collection}` }).click();
  await dialog.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(dialog.getByRole("button", { name: `Rename ${collection}` })).toHaveCount(0);
  await dialog.getByRole("button", { name: "Close" }).click();
}

test("a collection narrows questions and searches without granting anything", async ({ browser }) => {
  test.setTimeout(180_000);
  const name = `Money rules ${Date.now()}`;
  const empty = `Nothing yet ${Date.now()}`;
  const kim = await newSession(browser, "kim", WORKSPACE);
  await open(kim, "Documents");
  await kim.getByRole("button", { name: "Manage collections" }).click();
  const dialog = kim.getByRole("dialog", { name: "Collections" });
  await dialog.getByLabel("New collection").fill(name);
  await dialog.getByRole("button", { name: "Create" }).click();
  await expect(dialog.getByRole("button", { name: `Rename ${name}` })).toBeVisible();
  await dialog.getByRole("button", { name: "Close" }).click();

  try {
    const collections = (await openDetails(kim, "finance-expenses")).getByRole("region", { name: "Collections" });
    await collections.getByLabel("Add to a collection").selectOption({ label: name });
    await collections.getByRole("button", { name: "Add to collection" }).click();
    await expect(collections.getByRole("button", { name: `Remove from ${name}` })).toBeVisible();

    // Emma asks within it: the source comes from inside, and the answer says where it looked.
    const emma = await newSession(browser, "emma", WORKSPACE);
    await open(emma, "Ask");
    await emma.getByRole("button", { name: "New question" }).click();
    await choose(emma, name);
    const question = "Meals while travelling are reimbursed up to how much per day?";
    await emma.getByLabel("Your question").fill(question);
    await emma.getByLabel("Your question").press("Enter");
    await expect(emma.getByRole("heading", { level: 2, name: question })).toBeVisible();
    await expect(emma.getByRole("button", { name: /^Source 1: .*finance-expenses/i })).toBeVisible();
    await expect(emma.getByText(`Searched in ${name}`)).toBeVisible();

    // The choice comes back with the conversation.
    await emma.reload();
    await expect(emma.getByRole("button", { name: `Remove ${name}` })).toBeVisible();

    // Continued somewhere else, then reopened here: the newest choice comes back, not the cached
    // one.
    const tab = await newSession(browser, "emma", WORKSPACE);
    await open(tab, "Ask");
    await tab.getByRole("button", { name: new RegExp(`^${question}`) }).first().click();
    await tab.getByRole("button", { name: `Remove ${name}` }).click();
    const wider = "Who do I page if the primary oncall engineer does not answer?";
    await tab.getByLabel("Your question").fill(wider);
    await tab.getByLabel("Your question").press("Enter");
    await expect(tab.getByRole("status").filter({ hasText: "Answer ready" })).toBeAttached();
    await tab.getByLabel("Your question").fill("Meals while travelling?");
    await choose(tab, name);
    await tab.getByLabel("Your question").press("Enter");
    await expect(tab.getByText(`Searched in ${name}`)).toHaveCount(2);
    await tab.context().close();
    await open(emma, "Search");
    await open(emma, "Ask");
    await emma.getByRole("button", { name: new RegExp(`^${question}`) }).first().click();
    await expect(emma.getByRole("region", { name: "Conversation" }).getByText(wider)).toBeVisible();
    await expect(emma.getByRole("button", { name: `Remove ${name}` })).toBeVisible();

    // A new question starts from everything again.
    await emma.getByRole("button", { name: "New question" }).click();
    await expect(emma.getByRole("button", { name: "All documents", exact: true })).toBeVisible();

    // Search keeps to the collection, although Emma can read the runbook.
    await open(emma, "Search");
    await choose(emma, name);
    await emma.getByLabel("What are you looking for?").fill("primary oncall engineer does not acknowledge");
    await emma.getByLabel("What are you looking for?").press("Enter");
    await expect(emma.getByText(`Searched in ${name}`)).toBeVisible();
    await expect(emma.getByRole("main").getByRole("button", { name: "eng-oncall-runbook" })).toHaveCount(0);

    // The list of choices fits a phone.
    await emma.setViewportSize({ width: 390, height: 844 });
    await emma.getByRole("button", { name: "Add another collection" }).click();
    const box = (await emma.getByRole("group", { name: "Choose what to search" }).boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(390);
    await emma.keyboard.press("Escape"); // closes it and hands the focus back
    await expect(emma.getByRole("button", { name: "Add another collection" })).toBeFocused();

    // Nothing to find inside an empty collection, and one click asks everything instead.
    await open(kim, "Documents");
    await kim.getByRole("button", { name: "Manage collections" }).click();
    await dialog.getByLabel("New collection").fill(empty);
    await dialog.getByRole("button", { name: "Create" }).click();
    await expect(dialog.getByRole("button", { name: `Rename ${empty}` })).toBeVisible();
    await dialog.getByRole("button", { name: "Close" }).click();
    await open(kim, "Ask");
    await kim.getByRole("button", { name: "New question" }).click();
    await choose(kim, empty);
    await kim.getByLabel("Your question").fill(question);
    await kim.getByLabel("Your question").press("Enter");
    await kim.getByRole("button", { name: "Ask all documents" }).click();
    await expect(kim.getByRole("button", { name: /^Source 1: / })).toBeVisible();

    // A conversation limited to a collection that has since been deleted can't be asked in until
    // the person removes it.
    await choose(kim, empty);
    await kim.getByLabel("Your question").fill(question);
    await kim.getByLabel("Your question").press("Enter");
    await expect(kim.getByText(`Searched in ${empty}`)).toHaveCount(2); // both limited questions
    await remove(kim, empty);
    await open(kim, "Ask");
    await kim.getByRole("button", { name: new RegExp(`^${question}`) }).first().click();
    await expect(kim.getByText("No longer available")).toBeVisible();
    await kim.getByLabel("Your question").fill(question);
    await expect(kim.getByRole("button", { name: "Ask", exact: true })).toBeDisabled();

    // From a document's details, straight to a question about it alone.
    const panel = await openDetails(kim, "hr-leave-policy");
    await panel.getByRole("button", { name: "Ask about this document" }).click();
    await expect(kim.getByRole("button", { name: "Remove hr-leave-policy" })).toBeVisible();
  } finally {
    await remove(kim, name);
  }
});
