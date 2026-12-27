import { expect, test } from "@playwright/test";
import { ask, newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";
const QUESTION = "Who do I page if the primary oncall engineer does not answer?";

test("an admin turns research on, and an employee sees the steps of a researched answer", async ({ browser }) => {
  const alice = await newSession(browser, "alice", WORKSPACE);
  await open(alice, "Settings");
  const allow = alice.getByRole("checkbox", { name: "Let people ask research questions" });
  const save = alice.getByRole("button", { name: "Save settings" });
  await allow.check();
  await save.click();
  await expect(alice.getByText("Saved.")).toBeVisible();

  try {
    const emma = await newSession(browser, "emma", WORKSPACE);
    await open(emma, "Ask");
    const research = emma.getByRole("checkbox", { name: /^Research/ });
    await expect(research).not.toBeChecked();
    await research.check();
    await ask(emma, QUESTION);
    const trace = emma.getByText("Researched in 1 step");
    await expect(trace).toBeVisible();
    await trace.click();
    await expect(emma.getByText(/^Searched for “/)).toBeVisible();
    await expect(emma.getByRole("button", { name: /^Source 1: /i })).toBeVisible();
  } finally {
    await allow.uncheck();
    await save.click();
    await expect(allow).not.toBeChecked();
  }
});
