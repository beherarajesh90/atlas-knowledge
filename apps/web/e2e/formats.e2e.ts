import { expect, test } from "@playwright/test";
import { newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";

test("a knowledge manager can read the extracted text of a document", async ({ browser }) => {
  const kim = await newSession(browser, "kim", WORKSPACE);
  await open(kim, "Documents");
  await kim.getByRole("button", { name: /eng-oncall-runbook/i }).first().click();
  const panel = kim.getByRole("complementary", { name: /Details for eng-oncall-runbook/i });
  await panel.getByRole("button", { name: "Show extracted text" }).click();
  await expect(panel.getByText(/passages? from version 1/)).toBeVisible();
  await expect(panel.getByText(/does not acknowledge within 10 minutes/i).first()).toBeVisible();
});

test("a web address that points inside the network is refused", async ({ browser }) => {
  const kim = await newSession(browser, "kim", WORKSPACE);
  await open(kim, "Documents");
  await kim.getByRole("button", { name: "From a web address" }).click();
  await kim.getByLabel("Web address").fill("http://127.0.0.1/");
  await kim.getByRole("button", { name: "Fetch" }).click();
  await expect(kim.getByText(/private or internal network/i)).toBeVisible();
});

test("a picture of text is read, labelled as recognised text, and found in the extracted text", async ({ browser }) => {
  const kim = await newSession(browser, "kim", WORKSPACE);
  await open(kim, "Documents");
  await kim
    .getByLabel("File", { exact: true })
    .setInputFiles("../../evals/datasets/formats-v1/corpus/whiteboard.png");
  await kim.getByRole("button", { name: "Upload", exact: true }).click();
  await kim.getByRole("button", { name: /whiteboard/i }).first().click();
  const panel = kim.getByRole("complementary", { name: /Details for whiteboard/i });
  // Recognition runs in the worker through the parser container, so wait for it to finish by
  // asking again until the text is there.
  await expect(async () => {
    const show = panel.getByRole("button", { name: "Show extracted text" });
    if (await show.isVisible()) await show.click();
    await expect(panel.getByText(/6284/).first()).toBeVisible({ timeout: 4000 });
    await panel.getByRole("button", { name: "Hide extracted text" }).click();
    await panel.getByRole("button", { name: "Show extracted text" }).click();
  }).toPass({ timeout: 180_000, intervals: [3000] });
  await expect(panel.getByText("Recognised text").first()).toBeVisible();
});

test("an admin turns on picture descriptions, a chart is described, and processing again follows the switch", async ({ browser }) => {
  test.setTimeout(300_000);
  // The stack runs with a fake vision model here. This checks the wiring from the Settings screen
  // through the worker to the badge on the passage, not what a real model would write.
  const alice = await newSession(browser, "alice", WORKSPACE);
  await open(alice, "Settings");
  const describe = alice.getByLabel("Describe charts and diagrams in uploaded files");
  await describe.check();
  await alice.getByLabel(/I understand where the pictures go/).check();
  await alice.getByRole("button", { name: "Save settings" }).click();
  await expect(alice.getByText("Saved.")).toBeVisible();

  const kim = await newSession(browser, "kim", WORKSPACE);
  await open(kim, "Documents");
  await kim
    .getByLabel("File", { exact: true })
    .setInputFiles("../../evals/datasets/pictures-v1/corpus/revenue-by-quarter.png");
  await kim.getByRole("button", { name: "Upload", exact: true }).click();
  await kim.getByRole("button", { name: /revenue-by-quarter/i }).first().click();
  const panel = kim.getByRole("complementary", { name: /Details for revenue-by-quarter/i });
  // Reading happens in the worker, so look again until the passages are what the step expects.
  // Each attempt loads the page afresh, because the screen keeps recent answers for a few seconds.
  let reloadFirst = false; // the panel is freshly open for the first look, and not for later ones
  const showText = async (expectation: () => Promise<void>) => {
    await expect(async () => {
      if (reloadFirst) {
        await kim.reload();
        await kim.getByRole("button", { name: /revenue-by-quarter/i }).first().click();
      }
      reloadFirst = true;
      await panel.getByRole("button", { name: "Show extracted text" }).click();
      await expectation();
    }).toPass({ timeout: 150_000, intervals: [4000] });
  };
  // The note about which model described the pictures comes from the version list, which the
  // screen may have fetched before the worker finished, so it is awaited in the same loop.
  await showText(async () => {
    await expect(panel.getByText("Described by a model").first()).toBeVisible({ timeout: 4000 });
    await expect(panel.getByText(/Pictures described by/)).toBeVisible({ timeout: 4000 });
  });

  // Turn it off and read the file again: the descriptions go.
  await alice.reload();
  await expect(describe).toBeChecked(); // the saved setting has loaded
  await describe.uncheck();
  await alice.getByRole("button", { name: "Save settings" }).click();
  await expect(alice.getByText("Saved.")).toBeVisible();
  await panel.getByRole("button", { name: "Process again" }).click();
  await showText(async () => {
    await expect(panel.getByText("Q4").first()).toBeVisible({ timeout: 4000 });
    await expect(panel.getByText("Described by a model")).toHaveCount(0, { timeout: 4000 });
  });
});
