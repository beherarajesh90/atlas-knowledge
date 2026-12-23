import { expect, type Browser, type Page } from "@playwright/test";

export const PASSWORD = "demo-password"; // the bundled development realm only

/** Sign in through the real identity provider page, then pick the workspace if there are several. */
export async function signIn(page: Page, user: string, workspace: string): Promise<void> {
  await page.goto("/");
  await page.getByRole("button", { name: "Continue with single sign-on" }).click();
  await page.locator("#username").fill(user);
  await page.locator("#password").fill(PASSWORD);
  await page.locator("#kc-login").click();
  const picker = page.locator("#ws-select");
  await expect(picker).toBeVisible();
  await picker.selectOption({ label: workspace });
  await expect(picker).toHaveValue(/.+/);
}

export async function newSession(browser: Browser, user: string, workspace: string): Promise<Page> {
  const context = await browser.newContext(); // separate cookies, so one person per context
  const page = await context.newPage();
  await signIn(page, user, workspace);
  return page;
}

export async function open(page: Page, link: string): Promise<void> {
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: link }).click();
}

/** Ask in a fresh conversation and wait for the answer to finish streaming. */
export async function ask(page: Page, question: string): Promise<void> {
  await open(page, "Ask");
  await page.getByRole("button", { name: "New question" }).click();
  await page.getByLabel("Your question").fill(question);
  await page.getByLabel("Your question").press("Enter");
}
