// Locate Playwright without bundling it: the current project first, then this kit's own folder, then a
// global npm install. Either `playwright` or `@playwright/test` works.
import path from "node:path";
import { execSync } from "node:child_process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const NAMES = ["playwright", "@playwright/test"];

function globalRoot() {
  try { return execSync("npm root -g", { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim(); } catch { return null; }
}

export function loadChromium() {
  const bases = [path.join(process.cwd(), "package.json"), path.join(here, "package.json")];
  const g = globalRoot();
  if (g) bases.push(path.join(g, "package.json"));
  for (const base of bases) {
    const req = createRequire(base);
    for (const name of NAMES) {
      try { return req(name).chromium; } catch { /* try the next location */ }
    }
  }
  console.error([
    "diagram-kit: Playwright not found (looked in the current project, the kit folder and the global npm root).",
    "Install it in the project you run from:   npm i -D playwright      (or: npm i -D @playwright/test)",
    "or globally:                               npm i -g playwright",
    "Then run from that project's folder. System Chrome is used by default; without it run `npx playwright install chromium`.",
  ].join("\n"));
  process.exit(2);
}

// System Chrome by default (CHROME_PATH overrides); fall back to Playwright's bundled Chromium.
export async function launch(chromium) {
  if (process.env.CHROME_PATH) return chromium.launch({ executablePath: process.env.CHROME_PATH });
  try { return await chromium.launch({ channel: "chrome" }); } catch (chromeErr) {
    try { return await chromium.launch(); } catch {
      console.error("diagram-kit: could not start Chrome or Playwright's Chromium. Install Google Chrome, set CHROME_PATH, or run `npx playwright install chromium`.");
      throw chromeErr;
    }
  }
}
