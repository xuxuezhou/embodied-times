#!/usr/bin/env node
// Phone preview for development: serves docs/ locally and opens an iPhone-sized Chrome window at the right edge of
// the screen. The window emulates an iPhone (viewport, pixel ratio, user agent, touch), and mouse drags arrive as
// touches, so swipes and taps behave as on the phone. Any change under docs/ reloads it.
//
//   node scripts/phone-preview.mjs [--device 15|se|max] [--path "?view=library"] [--docs DIR] [--port 8787]
//
// Ctrl+C stops the server and closes the window. No dependencies beyond Node 22 and Google Chrome.
import { spawn } from "node:child_process";
import { watch, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const DEVICES = {
  "15": { width: 393, height: 852, dpr: 3 },
  se: { width: 375, height: 667, dpr: 2 },
  max: { width: 430, height: 932, dpr: 3 },
};
const UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1";
const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";

const arg = (name, dflt) => { const i = process.argv.indexOf(`--${name}`); return i > 0 ? process.argv[i + 1] : dflt; };
const device = DEVICES[arg("device", "15")] ?? DEVICES["15"];
const docs = resolve(arg("docs", join(dirname(fileURLToPath(import.meta.url)), "..", "docs")));
const port = Number(arg("port", "8787"));
const cdpPort = port + 1;
const url = `http://127.0.0.1:${port}/${arg("path", "")}`;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Logical screen width, for placing the window at the right edge.
async function screenWidth() {
  const out = await new Promise((r) => {
    const p = spawn("osascript", ["-e", 'tell application "Finder" to get bounds of window of desktop']);
    let s = ""; p.stdout.on("data", (d) => (s += d)); p.on("close", () => r(s));
  });
  return Number(out.split(",")[2]) || 1512;
}

const server = spawn("python3", ["-m", "http.server", String(port), "--bind", "127.0.0.1"], { cwd: docs, stdio: "ignore" });
const profile = mkdtempSync(join(tmpdir(), "phone-preview-"));
const W = device.width, H = device.height + 28;  // + the app window's title bar
const x = (await screenWidth()) - W - 8;
const chrome = spawn(CHROME, [
  `--user-data-dir=${profile}`, `--remote-debugging-port=${cdpPort}`, "--no-first-run", "--no-default-browser-check",
  `--window-size=${W},${H}`, `--window-position=${x},40`, `--app=${url}`,
], { stdio: "ignore" });

let page;
for (let i = 0; i < 50 && !page; i++) {
  await sleep(200);
  try { page = (await (await fetch(`http://127.0.0.1:${cdpPort}/json`)).json()).find((t) => t.type === "page"); } catch {}
}
if (!page) { console.error("Chrome did not start"); process.exit(1); }

const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((r) => ws.addEventListener("open", r, { once: true }));
let id = 0;
const send = (method, params = {}) => ws.send(JSON.stringify({ id: ++id, method, params }));
const emulate = () => {
  send("Emulation.setDeviceMetricsOverride", { width: device.width, height: device.height, deviceScaleFactor: device.dpr, mobile: true });
  send("Emulation.setUserAgentOverride", { userAgent: UA, platform: "iPhone" });
  send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 5 });
  send("Emulation.setEmitTouchEventsForMouse", { enabled: true, configuration: "mobile" });
};
emulate();
send("Page.enable");
send("Page.reload", { ignoreCache: true });  // reload so the page starts with the emulated user agent and touch
ws.addEventListener("message", (e) => { if (JSON.parse(e.data).method === "Page.frameNavigated") emulate(); });

let timer;
watch(docs, { recursive: true }, (_, file) => {
  clearTimeout(timer);
  timer = setTimeout(() => { console.log(`changed ${file}, reloading`); send("Page.reload", { ignoreCache: true }); }, 150);
});

console.log(`phone preview: ${url}  (${device.width}x${device.height}; drag with the mouse to swipe)`);
console.log(`DevTools protocol on port ${cdpPort}. Ctrl+C to stop.`);
const stop = () => { chrome.kill(); server.kill(); rmSync(profile, { recursive: true, force: true }); process.exit(0); };
process.on("SIGINT", stop); process.on("SIGTERM", stop);
chrome.on("exit", stop);
