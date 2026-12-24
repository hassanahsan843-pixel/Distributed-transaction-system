import { defineConfig, devices } from "@playwright/test";

// The containers are reached under the names that people use: see scripts/browser.sh
export default defineConfig({
  testDir: "./journeys",
  outputDir: "/tmp/results",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  workers: 3,
  fullyParallel: true,
  reporter: [["list"]],
  use: { ...devices["Desktop Chrome"], trace: "off", screenshot: "only-on-failure" },
});
