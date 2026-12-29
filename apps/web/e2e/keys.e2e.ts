import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { newSession, open } from "./helpers";

const WORKSPACE = "Northwind Demo";
const MCP = "http://127.0.0.1:8000/mcp";

test.use({ actionTimeout: 20_000 });

async function setAllowed(page: Page, on: boolean) {
  await open(page, "Settings");
  const box = page.getByLabel("Allow API keys");
  await expect(box).toBeVisible();
  if ((await box.isChecked()) === on) return;
  await box.setChecked(on);
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByText("Saved.", { exact: true })).toBeVisible();
}

const rpc = (request: APIRequestContext, key: string, method: string, params?: object) =>
  request.post(MCP, { headers: { Authorization: `Bearer ${key}` }, data: { jsonrpc: "2.0", id: 1, method, params } });

test("a person makes a key, a tool reads with it, and revoking stops it", async ({ browser, request }) => {
  const alice = await newSession(browser, "alice", WORKSPACE);
  await setAllowed(alice, true);
  const emma = await newSession(browser, "emma", WORKSPACE);
  const name = `browser test ${Date.now()}`;
  let finished = false;
  try {
    await open(emma, "API keys");
    await emma.getByLabel("Name").fill(name);
    await emma.getByRole("button", { name: "Make a key" }).click();
    const key = await emma.getByLabel(`Key for ${name}`).inputValue();
    expect(key).toMatch(/^atlas_/);

    const listed = await rpc(request, key, "tools/call", { name: "list_documents", arguments: {} });
    expect(listed.status()).toBe(200);
    const body = await listed.json();
    expect(body.result.isError).toBe(false);
    expect(body.result.content[0].text).toContain("document_id");

    await emma.getByRole("button", { name: "Done" }).click();
    await expect(emma.getByText(key)).toHaveCount(0);
    await emma.getByRole("button", { name: `Revoke ${name}` }).first().click();
    await emma.getByRole("button", { name: "Revoke it" }).click();
    await expect(emma.getByRole("row").filter({ hasText: name }).getByText("Revoked")).toBeVisible();
    expect((await rpc(request, key, "ping")).status()).toBe(401);
    finished = true;
  } finally {
    try {
      await setAllowed(alice, false);
    } catch (err) {
      if (finished) throw err;
      console.log(`cleanup failed: ${String(err).split("\n")[0]}`);
    }
  }
});
