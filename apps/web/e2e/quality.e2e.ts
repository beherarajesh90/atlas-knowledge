import { expect, test } from "@playwright/test";
import { newSession, open } from "./helpers";

test("two stored evaluation runs can be compared", async ({ browser }) => {
  const alice = await newSession(browser, "alice", "Atlas Eval v3");
  await open(alice, "Quality");
  await expect(alice.getByRole("heading", { name: "Quality", level: 1 })).toBeVisible();
  await expect(alice.getByRole("table").first()).toBeVisible();

  await expect(alice.getByRole("heading", { name: "Compare two runs" })).toBeVisible();
  await expect(alice.getByText("What changed in the setup")).toBeVisible();
  await expect(alice.getByRole("columnheader", { name: "Baseline" }).first()).toBeVisible();
  await expect(alice.getByRole("columnheader", { name: "Candidate" }).first()).toBeVisible();
});

test("an employee is told they cannot see answer quality", async ({ browser }) => {
  const emma = await newSession(browser, "emma", "Northwind Demo");
  await expect(emma.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Quality" })).toHaveCount(0);
  await emma.goto("/quality");
  await expect(emma.getByText(/not allowed|don.t have access|permission/i).first()).toBeVisible();
});
