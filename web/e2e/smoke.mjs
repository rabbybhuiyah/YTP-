// End-to-end smoke test against a running stack with the demo seed loaded.
//   node e2e/smoke.mjs [baseUrl] [screenshotDir]
import { createRequire } from "node:module";
const { chromium } = createRequire(import.meta.url)("playwright");

const base = process.argv[2] ?? "http://localhost:3000";
const shots = process.argv[3];
const check = (ok, what) => { if (!ok) throw new Error(`FAILED: ${what}`); console.log(`ok  ${what}`); };
const shot = async (page, name) => { if (shots) await page.screenshot({ path: `${shots}/${name}.png`, fullPage: true }); };

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
const errors = [];
page.on("pageerror", (e) => errors.push(e.message));

await page.goto(`${base}/`);
await page.waitForURL("**/login");
check(true, "signed-out visitor is sent to the login page");

await page.fill("#email", "demo@retail-vision.dev");
await page.fill("#password", "wrong-password");
await page.click("button.primary");
await page.waitForSelector(".err");
check((await page.textContent(".err")).includes("Wrong email or password"), "wrong password is rejected with a message");

await page.fill("#password", "demo-password");
await page.click("button.primary");
await page.waitForURL("**/stores/*");
await page.waitForSelector(".chart svg path");
const visitors = await page.textContent(".tile .v");
check(/\d/.test(visitors), `overview shows visitors today (${visitors.trim()})`);
await page.waitForFunction(() => document.querySelectorAll(".chart svg").length === 4, null, { timeout: 10000 })
  .catch(() => {});
check((await page.locator(".chart svg").count()) === 4, "four charts render");
await page.locator(".chart svg").first().hover({ position: { x: 300, y: 100 } });
check(await page.locator(".tip").first().isVisible(), "chart shows a tooltip on hover");
await shot(page, "overview");
await page.click('button:has-text("7 days")');
await page.waitForTimeout(800);
await shot(page, "overview-7d");

await page.click('.nav a:has-text("Entrance")');
await page.waitForSelector(".stage svg polygon");
check((await page.locator(".zonelist li").count()) >= 3, "camera page lists the zones");
await page.waitForTimeout(800);
await shot(page, "camera");

const before = await page.locator(".zonelist li").count();
await page.click('button:has-text("Area")');
const box = await page.locator(".stage").boundingBox();
for (const [x, y] of [[0.75, 0.1], [0.95, 0.1], [0.95, 0.35], [0.75, 0.35]]) {
  await page.mouse.click(box.x + box.width * x, box.y + box.height * y);
}
await page.fill("#zone-name", "E2E aisle");
await page.click('button:has-text("Save zone")');
await page.waitForSelector('.zonelist li:has-text("E2E aisle")');
check((await page.locator(".zonelist li").count()) === before + 1, "a zone drawn on the image is saved");
await shot(page, "camera-new-zone");
page.once("dialog", (d) => d.accept());
await page.click('.zonelist li:has-text("E2E aisle") button:has-text("Delete")');
await page.waitForSelector('.zonelist li:has-text("E2E aisle")', { state: "detached" });
check(true, "the zone can be deleted again");

await page.click('.nav a:has-text("Store settings")');
await page.fill('input[aria-label="Device name"]', "E2E box");
await page.click('button:has-text("Add device")');
await page.waitForSelector("code.token");
check((await page.textContent("code.token")).startsWith("rvd_"), "creating a device shows its token once");
await shot(page, "settings");
page.once("dialog", (d) => d.accept());
await page.click('tr:has-text("E2E box") button:has-text("Remove")');
await page.waitForSelector('tr:has-text("E2E box")', { state: "detached" });

await page.setViewportSize({ width: 390, height: 844 });
await page.click('.nav a:has-text("Overview")');
await page.waitForSelector(".chart svg path");
const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
check(!overflow, "overview fits a phone screen without sideways scrolling");
await shot(page, "overview-phone");

check(errors.length === 0, `no uncaught page errors ${errors.join("; ")}`);
await browser.close();
