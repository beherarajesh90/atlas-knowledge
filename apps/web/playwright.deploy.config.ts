import { defineConfig } from "@playwright/test";

// The server setup on this machine: see e2e/deploy/smoke.deploy.ts and the "deploy" job of CI.
export default defineConfig({
  testDir: "e2e/deploy",
  testMatch: "*.deploy.ts",
  timeout: 90_000,
  expect: { timeout: 20_000 },
  workers: 1,
  reporter: process.env.CI ? [["github"], ["list"]] : "list",
  use: {
    baseURL: "https://localhost",
    ignoreHTTPSErrors: true, // Caddy's own certificate
    trace: "retain-on-failure",
  },
});
