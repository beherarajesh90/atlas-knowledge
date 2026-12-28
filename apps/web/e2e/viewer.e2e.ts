import { expect, test, type Page } from "@playwright/test";
import { newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";
const HANDBOOK = "../../evals/datasets/viewer-v1/corpus/handbook-print.pdf";
const LIMITS = "../../evals/datasets/formats-v1/corpus/expense-limits.xlsx";
const POLICY = "../../evals/datasets/formats-v1/corpus/remote-work-policy.docx";
const PICTURE = "../../evals/datasets/formats-v1/corpus/whiteboard.png";
const HOSTILE = "e2e/fixtures/link-and-script.pdf";

const viewerOf = (page: Page) => page.getByRole("complementary", { name: /^Document: / });

/** Add a file unless an earlier run already did, and wait until it has been read. */
async function add(page: Page, path: string): Promise<string> {
  const title = path.split("/").pop()!.replace(/\.\w+$/, "");
  await open(page, "Documents");
  await expect(page.getByRole("button", { name: /hr-leave-policy/i }).first()).toBeVisible(); // the list has loaded
  const row = page.getByRole("button", { name: new RegExp(title, "i") }).first();
  if ((await row.count()) === 0) {
    await page.locator("#doc-file").setInputFiles(path); // an open details panel also has a "File"
    await page.getByRole("button", { name: "Upload", exact: true }).click();
  }
  await row.click();
  const panel = page.getByRole("complementary", { name: new RegExp(`Details for ${title}`, "i") });
  await expect(async () => {
    await page.reload();
    await page.getByRole("button", { name: new RegExp(title, "i") }).first().click();
    await panel.getByRole("button", { name: "Show extracted text" }).click();
    await expect(panel.getByText(/passages? from version/)).toBeVisible({ timeout: 3000 });
  }).toPass({ timeout: 180_000, intervals: [3000] });
  return title;
}

/** Search and open the first result from the named document. Returns the result's button. */
async function openResult(page: Page, question: string, title: string) {
  await open(page, "Search");
  await page.getByLabel("What are you looking for?").fill(question);
  await page.getByLabel("What are you looking for?").press("Enter");
  const result = page.getByRole("main").getByRole("button", { name: title }).first();
  await result.click();
  await expect(viewerOf(page)).toBeVisible();
  return result;
}

test("a citation opens a PDF page with the passage marked, and Escape goes back", async ({ browser }) => {
  test.setTimeout(240_000);
  const kim = await newSession(browser, "kim", WORKSPACE);
  const title = await add(kim, HANDBOOK);
  const result = await openResult(kim, "how is the telescope mirror cleaned", title);
  const viewer = viewerOf(kim);
  await expect(viewer.locator(".pdf-bar").getByText("Page 1 of 2")).toBeVisible();
  await expect(viewer.locator("mark.cited").filter({ hasText: /mirror/i }).first()).toBeVisible();

  await viewer.getByRole("button", { name: "Next page" }).click();
  await expect(viewer.locator(".pdf-bar").getByText("Page 2 of 2")).toBeVisible();
  await kim.keyboard.press("ArrowLeft");
  await expect(viewer.locator(".pdf-bar").getByText("Page 1 of 2")).toBeVisible();

  const saved = kim.waitForEvent("download");
  await viewer.getByRole("button", { name: "Download original" }).click();
  expect((await saved).suggestedFilename()).toBe("handbook-print.pdf");

  await kim.keyboard.press("Escape");
  await expect(viewer).toHaveCount(0);
  await expect(result).toBeFocused();

  // On a phone the viewer covers the page, and the back button closes it.
  await kim.setViewportSize({ width: 390, height: 844 });
  await result.click();
  await expect(viewer.locator("canvas")).toBeVisible();
  expect((await viewer.boundingBox())?.width).toBe(390);
  await expect(result).not.toBeVisible();
  await kim.goBack();
  await expect(viewer).toHaveCount(0);
  await expect(result).toBeVisible();

  // A file that can't be fetched leaves the text, and can be tried again.
  await kim.setViewportSize({ width: 1280, height: 800 });
  await kim.route("**/file?version=*", (route) => route.abort());
  await result.click();
  await expect(viewer.getByText(/couldn.t be fetched/)).toBeVisible();
  await expect(viewer.locator("mark.wash").first()).toBeVisible();
  await kim.unroute("**/file?version=*");
  await viewer.getByRole("button", { name: "Try again" }).click();
  await expect(viewer.locator("mark.cited").first()).toBeVisible();
});

test("a spreadsheet opens as a table, a Word file as text, and a picture as a picture", async ({ browser }) => {
  test.setTimeout(400_000);
  const kim = await newSession(browser, "kim", WORKSPACE);
  const viewer = viewerOf(kim);

  const limits = await add(kim, LIMITS);
  await openResult(kim, "taxi daily limit", limits);
  await expect(viewer.getByRole("columnheader", { name: "Daily limit" })).toBeVisible();
  await expect(viewer.locator("tr.cited").filter({ hasText: "Taxi" })).toContainText("40 EUR");
  await kim.keyboard.press("Escape");
  // A spreadsheet uploaded before rows were saved gets its table by being processed again.
  await open(kim, "Documents");
  await kim.getByRole("button", { name: new RegExp(limits, "i") }).first().click();
  await expect(kim.getByRole("button", { name: "Process again" })).toBeVisible();

  const policy = await add(kim, POLICY);
  await openResult(kim, "work from home days per week", policy);
  await expect(viewer.locator("mark.wash").filter({ hasText: /three days per week/ }).first()).toBeVisible();
  await kim.keyboard.press("Escape");

  const picture = await add(kim, PICTURE);
  await open(kim, "Documents");
  await kim.getByRole("button", { name: new RegExp(picture, "i") }).first().click();
  await kim.getByRole("button", { name: "Open document" }).click();
  await expect(viewer.getByRole("img", { name: /as uploaded/ })).toBeVisible();
});

test("links and scripts inside a PDF are neither drawn nor run", async ({ browser }) => {
  test.setTimeout(240_000);
  const kim = await newSession(browser, "kim", WORKSPACE);
  const title = await add(kim, HOSTILE);
  const dialogs: string[] = [];
  const outside: string[] = [];
  kim.on("dialog", (d) => {
    dialogs.push(d.message());
    void d.dismiss();
  });
  kim.on("request", (r) => {
    if (r.url().includes("example.invalid")) outside.push(r.url());
  });
  await openResult(kim, "loading bay deliveries on Fridays", title);
  const viewer = viewerOf(kim);
  await expect(viewer.locator("mark.cited").filter({ hasText: /loading bay/i }).first()).toBeVisible();
  await expect(viewer.locator(".pdf-page a, .pdf-page input, .pdf-page button, .pdf-page section")).toHaveCount(0);
  const box = (await viewer.locator(".pdf-page").getByText("Read the site rules at example.invalid").boundingBox())!;
  await kim.mouse.click(box.x + 20, box.y + box.height / 2);
  expect(dialogs).toEqual([]);
  expect(outside).toEqual([]);
  expect(kim.context().pages()).toHaveLength(1);
});

test("an open document is cleared when access to it is taken away", async ({ browser }) => {
  const emma = await newSession(browser, "emma", WORKSPACE);
  await openResult(emma, "primary oncall engineer does not acknowledge", "eng-oncall-runbook");
  const viewer = viewerOf(emma);
  await expect(viewer.locator("mark").filter({ hasText: /10 minutes/i }).first()).toBeVisible();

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
    // Coming back to the tab asks for the passage again, and the answer is now no.
    await emma.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
    await expect(viewer.getByText(/no longer available/i)).toBeVisible();
    await expect(viewer.getByText(/does not acknowledge within 10 minutes/i)).toHaveCount(0);
  } finally {
    if ((await stop.count()) === 0) {
      const option = panel.getByLabel("Share with").locator("option", { hasText: /emma/i });
      await panel.getByLabel("Share with").selectOption((await option.getAttribute("value")) ?? "");
      await panel.getByRole("button", { name: "Add", exact: true }).click();
      await save.click();
      await expect(stop).toBeVisible();
    }
  }
});
