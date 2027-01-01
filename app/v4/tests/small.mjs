// 小功能：鏡頭工具點畫面看座標、深色模式。
// 用法：node small.mjs http://127.0.0.1:5185 截圖資料夾（後端要用八關都過的資料夾開）
import { openChrome, sleep } from "./chrome.mjs";
import { createWorker } from "./worker.mjs";

const [base = "http://127.0.0.1:5185", out = "."] = process.argv.slice(2);
const chrome = await openChrome(), page = await chrome.page(`${base}/`), worker = createWorker(page, base);
let bad = 0;
const must = (ok, name, more = "") => { if (!ok) bad += 1; console.log(`${ok ? "✔" : "✘"} ${name} ${ok ? "" : JSON.stringify(more)}`); };
const dots = () => page.run(() => [...document.querySelectorAll(".path-dot")].map((one) => one.getAttribute("aria-label")));
const until = async (test, limit = 60) => { for (let i = 0; i < limit * 4; i += 1) { if (await test()) return true; await sleep(250); } return false; };
try {
  for (let i = 0; i < 60 && !(await page.run(() => document.querySelectorAll(".path-dot").length)); i += 1) await sleep(300);
  await sleep(800); await page.run(() => document.querySelectorAll(".path-dot")[0].click()); await sleep(900);
  await worker.go(async () => (await dots())[0].includes("通過"), { limit: 120 });
  await page.run(() => [...document.querySelectorAll("button")].find((one) => one.innerText.trim() === "鏡頭").click());
  must(await until(() => page.run(() => Boolean(document.querySelector(".big-hole img.live-image"))), 30), "鏡頭工具有畫面");
  const box = await page.run(() => { const r = document.querySelector(".big-hole img").getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; });
  await page.mouse(box.x + box.w * 0.5, box.y + box.h * 0.5);
  must(await until(() => page.run(() => Boolean(document.querySelector(".spot small"))), 10), "點一下出現座標");
  const word = await page.run(() => document.querySelector(".spot small").innerText);
  const [, x, y] = word.match(/X (-?[\d.]+)\s+Y (-?[\d.]+)/) || [];
  must(Number(x) > 100 && Number(x) < 900 && Number(y) > 150 && Number(y) < 210, "畫面正中央是皮帶中間", word);
  await page.mouse(box.x + box.w * 0.3, box.y + box.h * 0.5); await sleep(900);
  const side = await page.run(() => document.querySelector(".spot small").innerText);
  must(side !== word && /第 \d 道/.test(side), "點在某一道上會寫是第幾道", side);
  await page.shot(`${out}/小_1_點座標.png`);
  await page.run(() => [...document.querySelectorAll(".tool-card button")].find((one) => (one.getAttribute("aria-label") || "").includes("關"))?.click()); await sleep(600);
  await page.click(".theme-flip"); await sleep(700);
  must(await page.run(() => document.documentElement.dataset.theme === "dark" && localStorage.getItem("v4-theme") === "dark"), "切成深色，而且記住");
  await page.shot(`${out}/小_2_深色_第1關.png`);
  await page.run(() => document.querySelectorAll(".path-dot")[7].click()); await sleep(1500);
  await page.shot(`${out}/小_3_深色_第8關.png`);
  await page.click("#tool-adjust"); await sleep(700); await page.click(".tool-card.adjust footer button"); await sleep(900);
  await page.shot(`${out}/小_4_深色_調整.png`);
  await page.click(".write-card .side-button", { text: "先不要" }); await sleep(300);
  await page.goto(`${base}/#show`); await sleep(2500);
  must(await page.run(() => document.documentElement.dataset.theme === "dark"), "展示網也跟著深色");
  await page.shot(`${out}/小_5_深色_展示網.png`);
  await page.goto(`${base}/`); await sleep(2500);
  await page.click(".theme-flip"); await sleep(400);
  must(await page.run(() => document.documentElement.dataset.theme === "light" && localStorage.getItem("v4-theme") === "light"), "切回淺色");
  must(page.errors.length === 0, "主控台沒有錯誤", page.errors);
} catch (error) { bad += 1; console.log("✘", error.stack.slice(0, 700)); await page.shot(`${out}/小_沒過.png`).catch(() => {}); }
console.log(bad ? `有 ${bad} 項不對` : "全過");
chrome.close();
process.exit(bad ? 1 : 0);
