// 載入「原本」→ 每關只快速核對 → 第 8 關量提前量、實吸 → 通過。node tests/load_full.mjs 網址 截圖資料夾
import { mkdirSync } from "node:fs";
import { createWorker } from "./worker.mjs";
import { openChrome, sleep } from "./chrome.mjs";

const [base, out] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const chrome = await openChrome({ width: 1366, height: 768 }), page = await chrome.page(base), worker = createWorker(page, base);
let failed = null;
try {
  await sleep(2500);
  await worker.go((now) => now.stage === "連線" && now.main?.label === "下一關", { limit: 200 });
  await page.click("button.main"); await sleep(900);
  await page.click(".side-button", { text: "載入測過的" }); await sleep(400);
  await page.click(".load-stages button", { text: "時間" }); await page.click(".soft", { text: "載入，再核對" }); await sleep(800);
  const began = Date.now();
  for (const name of ["手動", "鏡頭", "手臂", "靜態夾取", "辨識", "時間", "動態夾取"]) {
    if (name === "靜態夾取") { await page.click(".side-button", { text: "略過" }); await sleep(800); console.log("✔ 靜態略過"); continue; }
    await worker.go((now) => now.stage === name && now.result.includes("通過") && !now.result.includes("不算") && ["下一關", "到展示網"].includes(now.main?.label), { limit: 1500 });
    console.log(`✔ ${name}（累計 ${((Date.now() - began) / 1000).toFixed(0)} 秒）`);
    await page.shot(`${out}/${name}.png`);
    await page.click("button.main"); await sleep(600);
  }
  const truth = await worker.show();
  console.log("後端", JSON.stringify({ counts: truth.counts, missed: truth.missed, issues: truth.issues }), "過頭 mm", truth.items.filter((one) => one.arm).map((one) => one.fake?.gap).join(" "));
  if (truth.items.some((one) => one.steps?.length && !one.fake?.held)) throw new Error("有沒吸到的");
} catch (error) { failed = error; console.log("✘", error.stack); await page.shot(`${out}/卡住.png`).catch(() => {}); }
console.log("主控台錯誤", page.errors);
chrome.close();
process.exit(failed ? 1 : 0);
