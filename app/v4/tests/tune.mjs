// 運轉設定：調整卡開得起來、超出範圍不能套用、套用後第 8 關要重驗、啟動前會列出改了哪些欄位。
// 用法：node tune.mjs http://127.0.0.1:5185 截圖資料夾（後端要用八關都過的資料夾開）
import { openChrome, sleep } from "./chrome.mjs";
import { createWorker } from "./worker.mjs";

import { readFileSync } from "node:fs";
const [base = "http://127.0.0.1:5185", out = ".", data = ""] = process.argv.slice(2);
const chrome = await openChrome(), page = await chrome.page(`${base}/`), worker = createWorker(page, base);
let bad = 0;
const must = (ok, name, more = "") => { if (!ok) bad += 1; console.log(`${ok ? "✔" : "✘"} ${name} ${ok ? "" : JSON.stringify(more)}`); };
const type = (label, value) => page.run((name, text) => {
  const input = document.querySelector(`.write-card.tune input[aria-label^="${name}"]`);
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, text);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}, label, String(value));
const dots = () => page.run(() => [...document.querySelectorAll(".path-dot")].map((one) => one.getAttribute("aria-label")));
const stage = async (index) => { await page.run((at) => document.querySelectorAll(".path-dot")[at].click(), index); await sleep(900); };
try {
  for (let i = 0; i < 60 && !(await page.run(() => document.querySelectorAll(".path-dot").length)); i += 1) await sleep(300);
  await sleep(800);
  await stage(0);
  await worker.go(async () => (await dots())[0].includes("通過"), { limit: 120 });
  await stage(7);
  await page.click("#tool-adjust"); await sleep(700);
  must(await page.run(() => !document.querySelector(".tool-card.adjust footer button").disabled), "右側「調整」裡有帶速、速度、高度");
  await page.click(".tool-card.adjust footer button"); await sleep(900);
  await page.shot(`${out}/調整_1_打開.png`);
  const shown = await page.run(() => [...document.querySelectorAll(".write-card.tune input")].map((one) => `${one.getAttribute("aria-label")}=${one.value}`));
  must(shown.length === 11 && shown.includes("右臂搬運速度（mm/秒）=80") && shown.includes("左臂等待高度（mm）=40"), "列出帶速和兩臂各 5 項", shown);
  await type("右臂下降速度", 55); await sleep(300);
  must(await page.run(() => document.querySelector(".write-card.tune button.main").classList.contains("wait") && Boolean(document.querySelector(".write-card.tune td.bad"))), "超出範圍不能套用");
  await page.shot(`${out}/調整_2_超出範圍.png`);
  await type("右臂下降速度", 40); await type("右臂等待高度", 35); await type("帶速", 26); await sleep(200);
  await page.click(".write-card.tune .seg button", { text: "第 4 道" }); await sleep(200);
  await page.click(".write-card.tune button.main"); await sleep(1500);
  must(!(await page.run(() => Boolean(document.querySelector(".write-card.tune")))), "套用後卡片收起");
  const group = JSON.parse(readFileSync(`${data}/sim/progress.json`, "utf8")).group, tune = JSON.parse(readFileSync(`${data}/sim/proof.json`, "utf8"))[group].tune;
  must(tune.arms.right.down === 40 && tune.arms.right.hover === 35 && tune.first.right === "L4" && tune.arms.left.down === 50, "後端記下來了，左臂沒變", tune);
  must((await dots())[7].includes("沒核對過") && (await dots())[6].includes("通過"), "第 8 關照樣能跑、標沒核對過，第 7 關還是通過", await dots());
  await page.shot(`${out}/調整_3_要重驗.png`);
  const hello = await (await fetch(`${base}/api/v4/hello`)).json();
  must(hello.progress.stages.timing.data.belt.speed === 26 && hello.progress.stages.timing.data.belt.how === "typed", "帶速改成 26", hello.progress.stages.timing.data.belt);
  const rows = {};
  const watch = setInterval(() => page.run(() => [...document.querySelectorAll(".write-card:not(.tune) tbody tr")].map((one) => [one.querySelector("th").title, one.querySelector("b").innerText])).then((got) => got.forEach(([key, value]) => { rows[key] = value; })).catch(() => {}), 400);
  await page.click(".tool-card.adjust header .icon-button"); await sleep(400);
  await page.run(() => [...document.querySelectorAll(".path-dot")].at(-1).click()); await sleep(900); // 不用重做第 8 關，直接到展示頁
  await worker.go(async () => Object.keys(rows).length > 0, { limit: 120 });
  await sleep(900);
  clearInterval(watch);
  must(rows["arms.right.descend_speed_mm_min"] === "2400" && rows["arms.right.heights_above_belt_mm.hover"] === "35" && rows["lanes.L4.priority"] === "0" && rows["belt.speed_mm_s"] === "26"
    && !Object.keys(rows).some((one) => one.startsWith("arms.left.travel") || one.startsWith("arms.left.descend")), "啟動前列出改的欄位，沒調的不列", rows);
  await page.shot(`${out}/調整_4_啟動前確認.png`);
  must(page.errors.length === 0, "主控台沒有錯誤", page.errors);
} catch (error) { bad += 1; console.log("✘", error.stack.slice(0, 700)); await page.shot(`${out}/調整_沒過.png`).catch(() => {}); }
console.log(bad ? `有 ${bad} 項不對` : "全過");
chrome.close();
process.exit(bad ? 1 : 0);
