// 認設備：列出鏡頭與序列埠、對調後記下來、相關的關變成要重驗、對調回來還能連。
// 用法：node wire.mjs http://127.0.0.1:5185 截圖資料夾 資料夾（後端要用八關都過的資料夾開）
import { readFileSync } from "node:fs";
import { openChrome, sleep } from "./chrome.mjs";
import { createWorker } from "./worker.mjs";

const [base = "http://127.0.0.1:5185", out = ".", data = ""] = process.argv.slice(2);
const chrome = await openChrome(), page = await chrome.page(`${base}/`), worker = createWorker(page, base);
let bad = 0;
const must = (ok, name, more = "") => { if (!ok) bad += 1; console.log(`${ok ? "✔" : "✘"} ${name} ${ok ? "" : JSON.stringify(more)}`); };
const dots = () => page.run(() => [...document.querySelectorAll(".path-dot")].map((one) => one.getAttribute("aria-label")));
const until = async (test, limit = 60) => { for (let i = 0; i < limit * 4; i += 1) { if (await test()) return true; await sleep(250); } return false; };
const card = () => page.run(() => ({
  cameras: [...document.querySelectorAll(".wire-cameras figure")].map((one) => ({ img: Boolean(one.querySelector("img")?.naturalWidth), role: one.querySelector('button[aria-pressed="true"]')?.innerText || "" })),
  arms: [...document.querySelectorAll(".wire-arms > div")].map((one) => `${one.querySelector("strong").innerText}=${one.querySelector('button[aria-pressed="true"]')?.innerText || ""}`),
}));
const open = async () => { await page.click(".dock-extra .side-button", { text: "認設備" }); return until(() => page.run(() => Boolean(document.querySelector(".wire-cameras figure"))), 40); };
const site = () => JSON.parse(readFileSync(`${data}/sim/site.json`, "utf8")).wiring;
try {
  for (let i = 0; i < 60 && !(await page.run(() => document.querySelectorAll(".path-dot").length)); i += 1) await sleep(300);
  await sleep(800); await page.run(() => document.querySelectorAll(".path-dot")[0].click()); await sleep(900);
  await worker.go(async () => (await dots())[0].includes("通過"), { limit: 120 });
  must(await open(), "第 1 關有「認設備」，打得開");
  await sleep(1200);
  const first = await card();
  must(first.cameras.length === 3 && first.cameras.every((one) => one.img) && first.cameras.map((one) => one.role).sort().join("") === "主右左".split("").sort().join(""), "三台鏡頭各有一張圖、各有位置", first);
  must(first.arms.join() === "左臂=COM5,右臂=COM3", "兩支手臂各有一個埠", first.arms);
  must((await worker.state()).claimed === false, "打開時已經先斷線");
  await page.shot(`${out}/認設備_1_打開.png`);
  const left = first.cameras.findIndex((one) => one.role === "左"), right = first.cameras.findIndex((one) => one.role === "右");
  await page.run((at) => [...document.querySelectorAll(".wire-cameras figure")][at].querySelectorAll(".seg button")[2].click(), left); // 原本左的那台改成右
  await page.click(".wire-arms .arm-left .seg button", { text: "COM3" }); await sleep(300);
  const now = await card();
  must(now.cameras[left].role === "右" && now.cameras[right].role === "左" && now.arms.join() === "左臂=COM3,右臂=COM5", "點一個，另一個自動對調", now);
  await page.shot(`${out}/認設備_2_對調.png`);
  await page.click(".write-card.wire button.main"); await sleep(1200);
  const kept = site();
  must(kept.ports.right === "COM5" && kept.ports.left === "COM3" && kept.cameras.left !== kept.cameras.right, "記在這個現場的設定裡", kept);
  const marks = await dots();
  must(marks[1].includes("未到") && marks[2].includes("要重驗") && marks[3].includes("要重驗") && marks[7].includes("要重驗"), "手動要整關重做；鏡頭、手臂、動態要重驗", marks);
  await page.shot(`${out}/認設備_3_要重驗.png`);
  must(await open(), "再打開一次"); await sleep(800);
  await page.run((at) => [...document.querySelectorAll(".wire-cameras figure")][at].querySelectorAll(".seg button")[1].click(), left);
  await page.click(".wire-arms .arm-left .seg button", { text: "COM5" }); await sleep(300);
  await page.click(".write-card.wire button.main"); await sleep(1200);
  must(site().ports.right === "COM3" && site().ports.left === "COM5", "對調回來", site());
  await worker.go(async () => (await dots())[0].includes("通過"), { limit: 120 });
  must((await dots())[0].includes("通過"), "照原來的對應，第 1 關連得上");
  must(page.errors.length === 0, "主控台沒有錯誤", page.errors);
} catch (error) { bad += 1; console.log("✘", error.stack.slice(0, 700)); await page.shot(`${out}/認設備_沒過.png`).catch(() => {}); }
console.log(bad ? `有 ${bad} 項不對` : "全過");
chrome.close();
process.exit(bad ? 1 : 0);
