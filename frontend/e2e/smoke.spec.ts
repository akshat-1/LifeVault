import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

const DEVICE_B = "http://127.0.0.1:8798";

async function storageIsEmpty(page: Page) {
  const s = await page.evaluate(async () => ({
    local: window.localStorage.length,
    session: window.sessionStorage.length,
    idb: (await indexedDB.databases()).length,
    cookie: document.cookie,
  }));
  expect(s).toEqual({ local: 0, session: 0, idb: 0, cookie: "" });
}

async function capture(page: Page, text: string, opts: { pill?: RegExp } = {}) {
  await page.getByTestId("open-capture").click();
  const input = page.getByRole("textbox", { name: "Capture or search" });
  await input.fill(text);
  if (opts.pill) await expect(page.getByTestId("parse-pills")).toContainText(opts.pill);
  await input.press("Enter");
  await expect(input).toBeHidden();
}

const nav = (page: Page, name: string) => page.getByRole("navigation", { name: "Main" }).getByRole("button", { name, exact: true }).click();

test("create → capture → attach → pay → done → lock → export → cold load on a new device", async ({ page }) => {
  // 1. Create the vault and read the Master Key once.
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Start a new vault" })).toBeVisible();
  await page.getByTestId("create-vault").click();
  const masterKey = (await page.getByTestId("master-key").textContent())!.trim();
  expect(masterKey).toMatch(/^LVK1(-[A-Z2-7]{4}){13}-[A-Z2-7]{3}$/);
  await expect(page.getByTestId("key-saved")).toBeDisabled();
  await page.getByLabel("Last block of the Master Key").fill(masterKey.split("-").at(-1)!);
  await page.getByTestId("key-saved").click();
  await expect(page.getByTestId("pulse-headline")).toBeVisible();
  await storageIsEmpty(page);

  // 2. Natural-language capture with live parse pills.
  await capture(page, "Rent ₹18,000 due 5th monthly #rent", { pill: /₹18,000/ });
  await capture(page, "Fix login bug #work tomorrow", { pill: /Due tomorrow/ });

  await nav(page, "Stream");
  const rentRow = page.getByTestId("item-row").filter({ hasText: "Rent" });
  await expect(rentRow).toBeVisible();
  await expect(page.getByTestId("item-row").filter({ hasText: "Fix login bug" })).toContainText("Due tomorrow");

  // 3. Attach a receipt inside the detail sheet.
  await rentRow.click();
  await page.getByTestId("file-input").setInputFiles({ name: "receipt.txt", mimeType: "text/plain", buffer: Buffer.from("Rent receipt, December\n".repeat(20)) });
  await expect(page.getByTestId("attachment")).toContainText("receipt.txt");

  // 4. Pay the recurring bill: ledger row appears and the due date rolls forward.
  const dueBefore = await page.getByLabel("Due", { exact: true }).inputValue();
  await page.getByTestId("pay").click();
  await page.getByTestId("confirm-pay").click();
  await expect(page.getByTestId("ledger")).toContainText("₹18,000");
  await expect(page.getByText(/Paid\. Next due/)).toBeVisible();
  const dueAfter = await page.getByLabel("Due", { exact: true }).inputValue();
  expect(dueAfter > dueBefore).toBe(true);
  await page.keyboard.press("Escape");

  // 5. Log a win.
  await capture(page, "done: shipped v1", { pill: /Done/ });
  await nav(page, "Done Vault");
  await expect(page.getByTestId("item-row").filter({ hasText: "Shipped v1" })).toBeVisible();

  // 6. Lock: the gate returns and nothing was left in browser storage.
  await page.getByTestId("lock").click();
  await expect(page.getByRole("heading", { name: "Vault locked" })).toBeVisible();
  await expect(page.getByTestId("item-row")).toHaveCount(0);
  await storageIsEmpty(page);
  const locked = await page.request.get("/api/items");
  expect(locked.status()).toBe(423);

  // Disk holds only the encrypted mirror: no plaintext SQLite or titles.
  const dataA = process.env.LV_E2E_DATA_A!;
  for (const f of readdirSync(dataA)) {
    if (!f.endsWith(".pvault")) continue;
    const bytes = readFileSync(join(dataA, f));
    expect(bytes.includes("SQLite format 3")).toBe(false);
    expect(bytes.includes("Fix login bug")).toBe(false);
  }

  // 7. Unlock again with the key (typo check first), then export the encrypted vault.
  const keyBox = page.getByRole("textbox", { name: "Master Key" });
  await keyBox.fill(masterKey.slice(0, -1) + (masterKey.endsWith("A") ? "B" : "A"));
  await expect(page.getByText(/typo|can’t appear/)).toBeVisible();
  await keyBox.fill(masterKey.toLowerCase().replaceAll("-", " "));
  await page.getByTestId("unlock").click();
  await expect(page.getByTestId("pulse-headline")).toBeVisible();
  await nav(page, "Vault");
  const [download] = await Promise.all([page.waitForEvent("download"), page.getByTestId("export-vault").click()]);
  const exportPath = await download.path();
  expect(readFileSync(exportPath).subarray(0, 4).toString()).toBe("PVLT");

  // 8. Cold load on a blank second device with only the file and the key.
  await page.goto(DEVICE_B);
  await page.getByTestId("goto-import").click();
  await page.getByTestId("import-file").setInputFiles(exportPath);
  await page.getByRole("textbox", { name: "Master Key" }).fill(masterKey);
  await expect(page.getByText("✓ Checksum OK")).toBeVisible();
  await page.getByTestId("import-vault").click();
  await expect(page.getByTestId("pulse-headline")).toBeVisible();
  await nav(page, "Stream");
  await expect(page.getByTestId("item-row").filter({ hasText: "Fix login bug" })).toBeVisible();
  await page.getByTestId("item-row").filter({ hasText: "Rent" }).click();
  await expect(page.getByTestId("attachment")).toContainText("receipt.txt");
  await expect(page.getByTestId("ledger")).toContainText("₹18,000");

  // The attachment bytes survive the round trip exactly.
  const [att] = await Promise.all([
    page.waitForEvent("download"),
    page.getByTestId("attachment").getByRole("button", { name: "Download" }).click(),
  ]);
  expect(readFileSync(await att.path()).toString()).toBe("Rent receipt, December\n".repeat(20));
  await storageIsEmpty(page);

  // 9. Quit from the UI: a final save, then the service really stops.
  await page.keyboard.press("Escape");
  await page.getByTestId("quit").click();
  await expect(page.getByTestId("quit-checks")).toContainText("saved on this device");
  await page.getByTestId("confirm-quit").click();
  await expect(page.getByTestId("stopped")).toContainText("Everything was saved");
  await expect
    .poll(async () => {
      try {
        return (await page.request.get(`${DEVICE_B}/api/health`, { timeout: 1000 })).status();
      } catch {
        return "down";
      }
    }, { timeout: 15_000 })
    .toBe("down");
  const runtimeB = join(process.env.LV_E2E_DATA_B!, "runtime.json");
  expect(existsSync(runtimeB)).toBe(false);
  expect(readFileSync(join(process.env.LV_E2E_DATA_B!, "vault.pvault")).subarray(0, 4).toString()).toBe("PVLT");
});
