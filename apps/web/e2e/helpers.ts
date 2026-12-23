import { expect, type Browser, type Page } from "@playwright/test";

export const PASSWORD = "demo-password"; // the bundled development realm only

/** Sign in through the real identity provider page, then pick the workspace if there are several. */
export async function signIn(page: Page, user: string, workspace: string): Promise<void> {
  await page.goto("/");
  await page.getByRole("button", { name: "Continue with single sign-on" }).click();
  await page.locator("#username").fill(user);
  await page.locator("#password").fill(PASSWORD);
  await page.locator("#kc-login").click();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
  const picker = page.locator("#ws-select"); // people in only one workspace get plain text instead
  if ((await picker.count()) > 0) {
    await picker.selectOption({ label: workspace });
    await expect(picker).toHaveValue(/.+/);
  } else {
    await expect(page.getByText(workspace).first()).toBeVisible();
  }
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

/**
 * Ask in a fresh conversation and wait until the answer is complete. Waiting for the new reply to
 * appear first matters: the "Answer ready" notice of an earlier question can still be on the page.
 */
export async function ask(page: Page, question: string): Promise<void> {
  await open(page, "Ask");
  await page.getByRole("button", { name: "New question" }).click();
  await page.getByLabel("Your question").fill(question);
  await page.getByLabel("Your question").press("Enter");
  await expect(
    page.getByRole("region", { name: "Conversation" }).getByText("Atlas", { exact: true }),
  ).toBeVisible(); // the new reply has started
  await expect(page.getByRole("status").filter({ hasText: "Answer ready" })).toBeAttached();
  // The page then reloads the saved conversation; its title heading is there only once that has
  // loaded, with the sources. Checking for a missing source before this would pass for the wrong
  // reason, while the page still shows "Opening the conversation".
  await expect(page.getByRole("heading", { level: 2, name: question })).toBeVisible();
}
