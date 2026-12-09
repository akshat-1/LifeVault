import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { defineConfig, devices } from "@playwright/test";

// Two real backends serving the built SPA: device A (full flow) and a blank device B (cold load).
const python = process.env.LIFEVAULT_PYTHON ?? (process.platform === "win32" ? "python" : "python3");
const backend = resolve(import.meta.dirname, "../backend");
const dataA = process.env.LV_E2E_DATA_A ?? mkdtempSync(join(tmpdir(), "lifevault-e2e-a-"));
const dataB = process.env.LV_E2E_DATA_B ?? mkdtempSync(join(tmpdir(), "lifevault-e2e-b-"));
process.env.LV_E2E_DATA_A = dataA;
process.env.LV_E2E_DATA_B = dataB;

const server = (port: number, dataDir: string) => ({
  command: `"${python}" -m app --strict-port --port ${port} --data-dir "${dataDir}" --log-level warning`,
  cwd: backend,
  url: `http://127.0.0.1:${port}/api/health`,
  reuseExistingServer: false,
  timeout: 60_000,
  stdout: "pipe" as const,
  stderr: "pipe" as const,
});

export default defineConfig({
  testDir: "e2e",
  timeout: 90_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: {
    baseURL: "http://127.0.0.1:8799",
    trace: "retain-on-failure",
    acceptDownloads: true,
    viewport: { width: 1360, height: 900 },
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1360, height: 900 } } }],
  webServer: [server(8799, dataA), server(8798, dataB)],
});
