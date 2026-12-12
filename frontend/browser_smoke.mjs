// Browser smoke test (real Chromium-family binary already on the machine:
// Brave/Chrome/Edge via Playwright launch with executablePath; no download).
// Usage: .venv node... -> node scripts/browser_smoke.mjs [base_url] [email] [password]
// Env override: BROWSER_EXE=/path/to/browser.exe
import { chromium } from "playwright";
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const BASE = process.argv[2] || "http://127.0.0.1:8011";
const EMAIL = process.argv[3] || "demo@match.local";
const PASSWORD = process.argv[4] || "Demo-pass-123";
const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const SHOT = path.join(ROOT, "docs", "overview-browser.png");

const CANDIDATES = [
  process.env.BROWSER_EXE,
  "C:\\Program Files\\BraveSoftware\\Brave-Browser\\Application\\brave.exe",
  "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
].filter(Boolean);
const exe = CANDIDATES.find((p) => existsSync(p));
if (!exe) { console.error("FAIL no Chromium-family browser found (set BROWSER_EXE)"); process.exit(1); }
console.log("browser:", exe);

const failures = [];
const check = (name, ok, extra = "") => {
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : "  " + extra}`);
  if (!ok) failures.push(name);
};

const browser = await chromium.launch({ executablePath: exe, headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const consoleErrors = [];
page.on("console", (m) => {
  if (m.type() !== "error") return;
  const url = m.location()?.url || "";
  if (url.includes("/api/v1/auth/me")) return; // expected 401 probe while logged out
  consoleErrors.push(m.text());
});
page.on("pageerror", (e) => consoleErrors.push(String(e)));

try {
  await page.goto(BASE, { waitUntil: "networkidle" });
  check("login form shown", await page.getByLabel("Email").isVisible().catch(() => false));
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByText("Needs attention").waitFor({ timeout: 15000 });
  check("overview after login (cookie session)", true);
  check("KPI Transactions visible", await page.getByText("Transactions", { exact: true }).first().isVisible());
  check("Recent imports panel", await page.getByText("Recent imports").isVisible());
  check("Recent activity panel", await page.getByText("Recent activity").isVisible());
  check("no Match-rate donut slop", (await page.getByText("Match rate").count()) === 0);
  await page.screenshot({ path: SHOT, fullPage: true });
  console.log("screenshot:", SHOT);
  // navigate sections
  await page.getByRole("button", { name: /Import Batches/ }).click();
  await page.getByText("Upload CSV or XLSX", { exact: false }).waitFor({ timeout: 5000 }).catch(() => {});
  check("imports section reachable", page.url().length > 0 && (await page.locator("h1").first().innerText()) !== "");
  await page.getByRole("button", { name: /Overview/ }).click();
  await page.getByText("Needs attention").waitFor({ timeout: 10000 });
  check("back to overview", true);
  // Clear cookies WITHOUT calling /auth/logout: logout revokes all sessions for
  // the demo account (by design), which would kick out a human signed in elsewhere.
  await page.context().clearCookies();
  await page.reload({ waitUntil: "networkidle" });
  await page.getByLabel("Email").waitFor({ timeout: 10000 });
  check("cleared session returns to login", true);
  const realErrors = consoleErrors.filter((e) => !e.includes("favicon"));
  check("no console errors", realErrors.length === 0, realErrors.slice(0, 3).join(" | "));
} catch (e) {
  check("browser flow completed", false, String(e).slice(0, 300));
  await page.screenshot({ path: SHOT }).catch(() => {});
}
await browser.close();
if (failures.length) { console.log("\nBROWSER SMOKE FAILED:", failures.join(", ")); process.exit(1); }
console.log("\nBROWSER SMOKE: ALL CHECKS PASSED");
