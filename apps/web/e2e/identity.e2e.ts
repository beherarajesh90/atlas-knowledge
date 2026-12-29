import { expect, test } from "@playwright/test";
import { newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";

test.use({ actionTimeout: 20_000 });

test("a linked group takes its members from the sign-in provider, and a program gets an account", async ({ browser }) => {
  test.setTimeout(180_000);
  const stamp = Date.now();
  const alice = await newSession(browser, "alice", WORKSPACE);
  await open(alice, "Groups");
  await alice.getByLabel("New group").fill(`Sign-in engineers ${stamp}`);
  await alice.getByRole("button", { name: "Create" }).click();
  // The demo realm puts emma in its "engineering" group.
  await alice.getByLabel("Group name at your sign-in provider").fill("engineering");
  await alice.getByRole("button", { name: "Link", exact: true }).click();
  await expect(alice.getByText(/Members come from the group "engineering"/)).toBeVisible();
  await expect(alice.getByLabel("Add a person")).toHaveCount(0);

  await newSession(browser, "emma", WORKSPACE); // her new token brings her in
  await alice.reload();
  await alice.getByRole("button", { name: new RegExp(`Sign-in engineers ${stamp}`) }).click();
  await expect(alice.getByRole("listitem").filter({ hasText: "emma@atlas.demo" })).toBeVisible();
  // Delete it, so the name is free for the next run.
  await alice.getByRole("button", { name: "Delete group" }).click();
  await alice.getByRole("button", { name: "Delete group" }).click();
  await expect(alice.getByRole("button", { name: new RegExp(`Sign-in engineers ${stamp}`) })).toHaveCount(0);

  await open(alice, "People");
  await alice.getByLabel("New service account").fill(`Bot ${stamp}`);
  await alice.getByRole("button", { name: "Add", exact: true }).click();
  await expect(alice.getByRole("button", { name: `Make a key for Bot ${stamp}` })).toBeVisible();
});
