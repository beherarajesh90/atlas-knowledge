import { expect, test } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

// The server setup (docker-compose.prod.yml), through its one public door. CI starts it for
// "localhost" with a certificate Caddy makes itself, and adds the account signed in with here.
const USER = process.env.ATLAS_SMOKE_USER ?? "";
const PASSWORD = process.env.ATLAS_SMOKE_PASSWORD ?? "";

test("a person signs in, adds a PDF, reads it and gets a cited answer", async ({ page }) => {
  test.setTimeout(300_000);
  const blocked: string[] = [];
  page.on("console", (m) => {
    if (m.text().includes("Content Security Policy")) blocked.push(m.text());
  });

  await page.goto("/");
  await page.getByRole("button", { name: "Continue with single sign-on" }).click();
  await page.locator("#username").fill(USER);
  await page.locator("#password").fill(PASSWORD);
  await page.locator("#kc-login").click();
  await page.getByLabel("Workspace name").fill("Smoke test");
  await page.getByRole("button", { name: "Create workspace" }).click();

  const nav = page.getByRole("navigation", { name: "Main" });
  await nav.getByRole("link", { name: "Documents" }).click();
  await page.locator("#doc-file").setInputFiles("../../evals/datasets/viewer-v1/corpus/handbook-print.pdf");
  await page.getByRole("button", { name: "Upload", exact: true }).click();

  // Search finds it once the worker has read it; the viewer then draws the page (pdf.js, under
  // the Content-Security-Policy).
  await nav.getByRole("link", { name: "Search" }).click();
  const result = page.getByRole("main").getByRole("button", { name: /handbook-print/ }).first();
  await expect(async () => {
    await page.getByLabel("What are you looking for?").fill("how is the telescope mirror cleaned");
    await page.getByLabel("What are you looking for?").press("Enter");
    await expect(result).toBeVisible({ timeout: 3000 });
  }).toPass({ timeout: 180_000, intervals: [3000] });
  await result.click();
  const viewer = page.getByRole("complementary", { name: /^Document: / });
  await expect(viewer.locator(".pdf-bar").getByText("Page 1 of 2")).toBeVisible();
  await expect(viewer.locator("mark.cited").first()).toBeVisible();

  // The answer streams through the proxy.
  await nav.getByRole("link", { name: "Ask" }).click();
  await page.getByRole("button", { name: "New question" }).click();
  await page.getByLabel("Your question").fill("How is the telescope mirror cleaned?");
  await page.getByLabel("Your question").press("Enter");
  await expect(page.getByRole("status").filter({ hasText: "Answer ready" })).toBeAttached({ timeout: 60_000 });

  expect(blocked).toEqual([]);
});

test("only the app, the API and the sign-in pages are reachable", async ({ request }) => {
  const closed = [
    "/idp/admin/",
    "/idp/realms/master/.well-known/openid-configuration",
    "/idp/realms/atlas/..;/master/.well-known/openid-configuration",
    "/idp/realms/atlas/%2e%2e/master/.well-known/openid-configuration",
    "/idp/realms/atlas/clients-registrations/openid-connect",
    "/metrics",
    "/health/ready",
  ];
  for (const path of closed) {
    const answer = await request.get(path);
    expect(answer.status(), path).toBe(404);
  }
  // Nobody can try passwords from a script, even with a right one.
  for (const client of ["admin-cli", "atlas-web"]) {
    const grant = await request.post("/idp/realms/atlas/protocol/openid-connect/token", {
      form: { grant_type: "password", client_id: client, username: USER, password: PASSWORD },
    });
    expect([400, 401], client).toContain(grant.status());
  }
  const open = await request.get("/idp/realms/atlas/.well-known/openid-configuration");
  expect((await open.json()).issuer).toBe("https://localhost/idp/realms/atlas");
  const app = await request.get("/");
  expect(app.headers()["strict-transport-security"]).toBeTruthy();
  expect(app.headers()["content-security-policy"]).toContain("frame-ancestors 'none'");
  expect((await request.get("/api/v1/me")).status()).toBe(401);
});
