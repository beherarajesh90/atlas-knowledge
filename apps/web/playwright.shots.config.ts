import { defineConfig } from "@playwright/test";

// Takes the README screenshots against the live stack with the real answer model. Not part of CI.
export default defineConfig({
  testDir: "e2e",
  testMatch: "*.shots.ts",
  timeout: 240_000,
  expect: { timeout: 120_000 },
  workers: 1,
  reporter: "list",
  use: { baseURL: "http://localhost:5173", channel: "chrome", viewport: { width: 1280, height: 800 } },
});
