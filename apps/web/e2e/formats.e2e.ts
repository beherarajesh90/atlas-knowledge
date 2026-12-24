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
