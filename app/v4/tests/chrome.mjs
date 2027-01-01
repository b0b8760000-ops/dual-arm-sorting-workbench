// 無視窗 Chrome：用真的滑鼠事件點畫面。只開自己的 Chrome，用完只關自己的。
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const EXE = ["C:/Program Files/Google/Chrome/Application/chrome.exe", "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"].find(existsSync);
export const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

export async function openChrome({ port = Number(process.env.CHROME_PORT) || 9455, width = 1366, height = 768 } = {}) {
  const child = spawn(EXE, ["--headless=new", `--remote-debugging-port=${port}`, `--user-data-dir=${mkdtempSync(join(tmpdir(), "v4-chrome-"))}`, `--window-size=${width},${height}`, "--no-first-run", "--disable-extensions", "--mute-audio",
    "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", ...(process.env.CHROME_GPU ? ["--use-angle=d3d11", "--ignore-gpu-blocklist"] : ["--enable-unsafe-swiftshader"]), "about:blank"], { stdio: "ignore" });
  const list = async (path, options) => (await fetch(`http://127.0.0.1:${port}/json${path}`, options)).json();
  for (let i = 0; i < 60; i += 1) { try { await list("/version"); break; } catch { await sleep(250); } }
  async function page(url) {
    const target = await list(`/new?${encodeURIComponent("about:blank")}`, { method: "PUT" });
    const socket = new WebSocket(target.webSocketDebuggerUrl), waiting = new Map(), errors = [];
    await new Promise((done) => { socket.onopen = done; });
    let id = 0;
    socket.onmessage = ({ data }) => {
      const message = JSON.parse(data);
      if (message.id) { const [ok, no] = waiting.get(message.id); waiting.delete(message.id); message.error ? no(new Error(message.error.message)) : ok(message.result); return; }
      if (message.method === "Runtime.exceptionThrown") errors.push(message.params.exceptionDetails.exception?.description || message.params.exceptionDetails.text);
      if (message.method === "Runtime.consoleAPICalled" && message.params.type === "error") errors.push(message.params.args.map((one) => one.value || one.description).join(" "));
    };
    const send = (method, params = {}) => new Promise((ok, no) => { id += 1; waiting.set(id, [ok, no]); socket.send(JSON.stringify({ id, method, params })); });
    await send("Page.enable"); await send("Runtime.enable");
    await send("Emulation.setFocusEmulationEnabled", { enabled: true }); // 開第二頁時，第一頁也當成看得到
    await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
    const run = async (fn, ...args) => {
      const got = await send("Runtime.evaluate", { expression: `(${fn})(...${JSON.stringify(args)})`, awaitPromise: true, returnByValue: true });
      if (got.exceptionDetails) throw new Error(got.exceptionDetails.exception?.description || "evaluate");
      return got.result.value;
    };
    const mouse = async (x, y, taps = 1) => {
      await send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
      for (let i = 0; i < taps; i += 1) for (const type of ["mousePressed", "mouseReleased"]) await send("Input.dispatchMouseEvent", { type, x, y, button: "left", clickCount: 1 });
    };
    /** 點一個元素的正中間；被別的東西蓋住就說出來。 */
    const click = async (selector, { text = null, taps = 1, index = 0 } = {}) => {
      const spot = await run((css, words, at) => {
        const all = [...document.querySelectorAll(css)].filter((one) => one.getClientRects().length && (words === null || one.innerText.includes(words) || (one.getAttribute("aria-label") || "").includes(words)));
        const node = all[at];
        if (!node) return null;
        node.scrollIntoView({ block: "nearest" });
        const box = node.getBoundingClientRect(), x = box.left + box.width / 2, y = box.top + box.height / 2, top = document.elementFromPoint(x, y);
        return { x, y, hit: node === top || node.contains(top), top: top?.outerHTML.slice(0, 120) };
      }, selector, text, index);
      if (!spot) return false;
      if (!spot.hit) throw new Error(`被蓋住：${selector} ${text} ← ${spot.top}`);
      await mouse(spot.x, spot.y, taps);
      return true;
    };
    const shot = async (file) => { const { data } = await send("Page.captureScreenshot", { format: "png" }); writeFileSync(file, Buffer.from(data, "base64")); };
    const goto = async (next) => { await send("Page.navigate", { url: next }); await sleep(1500); };
    if (url) await goto(url);
    return { run, click, mouse, shot, goto, errors, send, close: () => { socket.close(); return fetch(`http://127.0.0.1:${port}/json/close/${target.id}`).catch(() => {}); } };
  }
  return { page, close: () => child.kill() };
}
