import { defineConfig } from "@playwright/test";

// Records the walkthrough against the live stack with the real answer model. Not part of CI.
export default defineConfig({
  testDir: "e2e",
  testMatch: "*.video.ts",
  timeout: 600_000,
  expect: { timeout: 180_000 },
  workers: 1,
  reporter: "list",
  outputDir: "test-results/walkthrough",
  use: {
    baseURL: "http://localhost:5173",
    channel: "chrome",
    viewport: { width: 1280, height: 800 },
    video: { mode: "on", size: { width: 1280, height: 800 } },
  },
});
