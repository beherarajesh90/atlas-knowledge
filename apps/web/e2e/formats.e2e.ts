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
