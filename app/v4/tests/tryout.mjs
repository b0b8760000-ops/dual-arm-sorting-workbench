// 第 6 關「試看」：畫面有框、能換模型、拉信心值馬上生效並記下來。
// 用法：node tryout.mjs http://127.0.0.1:5185 截圖資料夾 資料夾（後端要用八關都過的資料夾開）
import { readFileSync } from "node:fs";
import { openChrome, sleep } from "./chrome.mjs";
import { createWorker } from "./worker.mjs";

const [base = "http://127.0.0.1:5185", out = ".", data = ""] = process.argv.slice(2);
const chrome = await openChrome(), page = await chrome.page(`${base}/`), worker = createWorker(page, base);
let bad = 0;
const must = (ok, name, more = "") => { if (!ok) bad += 1; console.log(`${ok ? "✔" : "✘"} ${name} ${ok ? "" : JSON.stringify(more)}`); };
const dots = () => page.run(() => [...document.querySelectorAll(".path-dot")].map((one) => one.getAttribute("aria-label")));
const stage = async (index) => { await page.run((at) => document.querySelectorAll(".path-dot")[at].click(), index); await sleep(900); };
const main = () => page.run(() => { const one = [...document.querySelectorAll("button.main")].filter((each) => each.getClientRects().length).at(-1); return one && { label: one.innerText.trim(), busy: one.getAttribute("aria-busy") === "true" }; });
const until = async (test, limit = 60) => { for (let i = 0; i < limit * 4; i += 1) { if (await test()) return true; await sleep(250); } return false; };
const slide = (name, value) => page.run((label, next) => {
  const input = document.querySelector(`.tryout input[aria-label="${label}"]`);
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, String(next));
  input.dispatchEvent(new Event("input", { bubbles: true })); input.dispatchEvent(new Event("change", { bubbles: true }));
}, name, value);
const live = () => JSON.parse(readFileSync(`${data}/sim/eye/conf.json`, "utf8"));
try {
  for (let i = 0; i < 60 && !(await page.run(() => document.querySelectorAll(".path-dot").length)); i += 1) await sleep(300);
  await sleep(800); await stage(0);
  await worker.go(async () => (await dots())[0].includes("通過"), { limit: 120 });
  await stage(5);
  await page.click(".side-button", { text: "重做" }); await sleep(800);
  await page.shot(`${out}/試看_0_重做.png`);
  for (let i = 0; i < 6 && (await main())?.label !== "用這個"; i += 1) { await page.click("button.main"); await sleep(900); }
  await until(async () => (await main())?.label === "用這個" && !(await main()).busy);
  await page.click("button.main", { text: "用這個" });
  must(await until(async () => page.run(() => Boolean(document.querySelector(".tryout input")))), "選好模型後進到「試看」", await main());
  must(await until(async () => (await main())?.label === "看好了", 120), "辨識開好了");
  const rows = await page.run(() => [...document.querySelectorAll(".tryout .line")].map((one) => one.innerText.replace(/\s+/g, " ").trim()));
  must(rows.join("|") === "物品 50%|橡皮擦瑕疵 15%|立可帶瑕疵 25%", "三條信心值是設定檔裡的", rows);
  await sleep(9000);
  await page.shot(`${out}/試看_1_有框.png`);
  await slide("物品信心值", 0.7); await slide("橡皮擦瑕疵信心值", 0.3); await sleep(1200);
  must(live().item === 0.7 && live().defect.eraser === 0.3 && live().defect["correction-tape"] === 0.25, "拉了馬上交給開著的辨識", live());
  const group = JSON.parse(readFileSync(`${data}/sim/progress.json`, "utf8")).group, proof = JSON.parse(readFileSync(`${data}/sim/proof.json`, "utf8"))[group];
  must(proof.conf?.item === 0.7 && proof.conf?.eraser === 0.3, "後端記下來了", proof.conf);
  await sleep(6000);
  await page.shot(`${out}/試看_2_調過.png`);
  const names = await page.run(() => [...document.querySelectorAll(".tryout .seg button")].map((one) => `${one.innerText.trim()}${one.getAttribute("aria-pressed") === "true" ? "*" : ""}`));
  must(names.filter((one) => one.endsWith("*")).length === 1 && names.length >= 2, "列出模型，現在用的那個亮著", names);
  await page.click(".tryout .seg button", { index: names.findIndex((one) => !one.endsWith("*")) });
  await until(async () => (await main())?.label === "載入中", 8);
  let calm = 0; await until(async () => { calm = (await main())?.label === "看好了" ? calm + 1 : 0; return calm >= 12; }, 120); // 換模型和重開辨識是兩段「載入中」，連續 3 秒能按才算好
  await page.shot(`${out}/試看_3_換模型.png`);
  const after = await page.run(() => ({ names: [...document.querySelectorAll(".tryout .seg button")].map((one) => `${one.innerText.trim()}${one.getAttribute("aria-pressed") === "true" ? "*" : ""}`), why: document.querySelector(".why, .fail-row")?.innerText || "" }));
  console.log("  換模型後", JSON.stringify(after));
  must(after.names.join() !== names.join() || after.why.includes("不認得"), "換了模型，或說明這個模型不能用", after);
  await slide("物品信心值", 0.65); must(await page.click("button.main", { text: "看好了" }), "看好了真的按到"); await sleep(1200); // 剛拉完馬上按：最後一次也要存到
  must(JSON.parse(readFileSync(`${data}/sim/proof.json`, "utf8"))[group].conf?.item === 0.65, "最後一次拉的信心值有存到");
  const went = Date.now(); must(await until(() => page.run(() => Boolean(document.querySelector(".pieces"))), 8), "看好了 → 放好品"); console.log("  又等了", Date.now() - went, "ms");
  must(page.errors.length === 0, "主控台沒有錯誤", page.errors);
} catch (error) { bad += 1; console.log("✘", error.stack.slice(0, 700)); await page.shot(`${out}/試看_沒過.png`).catch(() => {}); }
console.log(bad ? `有 ${bad} 項不對` : "全過");
chrome.close();
process.exit(bad ? 1 : 0);
