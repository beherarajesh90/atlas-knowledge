import { expect, test } from "@playwright/test";
import { newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";
declare const process: { env: Record<string, string | undefined> };

test.use({ actionTimeout: 20_000 });

test("a synced folder's files are read by the people its permissions name", async ({ browser }) => {
  // CI adds infra/demo/sources/handbook as a source of the demo workspace before these run.
  test.skip(!process.env.CI, "needs the demo folder configured as a source");
  test.setTimeout(180_000);
  const alice = await newSession(browser, "alice", WORKSPACE);
  await open(alice, "Sources");
  const source = alice.getByRole("region", { name: "Source handbook" });
  await expect(source.getByText("Up to date")).toBeVisible({ timeout: 90_000 });
  await expect(source.getByText(/3 documents/)).toBeVisible();

  const emma = await newSession(browser, "emma", WORKSPACE);
  await open(emma, "Documents");
  await expect(emma.getByRole("button", { name: "visitors.md" })).toBeVisible({ timeout: 90_000 });
  await expect(emma.getByRole("button", { name: "management/relocation.md" })).toHaveCount(0);

  const kim = await newSession(browser, "kim", WORKSPACE);
  await open(kim, "Documents");
  await expect(kim.getByRole("button", { name: "management/relocation.md" })).toBeVisible({ timeout: 90_000 });
});

test("chat from a Slack export is read by the channel's members", async ({ browser }) => {
  // CI adds infra/demo/sources/slack-export as a source of the demo workspace too.
  test.skip(!process.env.CI, "needs the demo export configured as a source");
  test.setTimeout(180_000);
  const alice = await newSession(browser, "alice", WORKSPACE);
  await open(alice, "Sources");
  const source = alice.getByRole("region", { name: "Source chat-sample" });
  await expect(source.getByText("Up to date")).toBeVisible({ timeout: 90_000 });
  await expect(source.getByText(/5 documents/)).toBeVisible();

  const emma = await newSession(browser, "emma", WORKSPACE);
  await open(emma, "Documents");
  await expect(emma.getByRole("button", { name: "#engineering 2026-11-03" })).toBeVisible({ timeout: 90_000 });
  await expect(emma.getByRole("button", { name: "#leadership 2026-11-04" })).toHaveCount(0);

  const kim = await newSession(browser, "kim", WORKSPACE);
  await open(kim, "Documents");
  await expect(kim.getByRole("button", { name: "#leadership 2026-11-04" })).toBeVisible({ timeout: 90_000 });
  await expect(kim.getByRole("button", { name: "#engineering 2026-11-03" })).toHaveCount(0);
});
