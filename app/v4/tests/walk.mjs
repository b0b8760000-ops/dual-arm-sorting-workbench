// 從第 1 關點到第 8 關，再開展示運轉，核對工作台、展示網、後端三邊的數字。
// 用法：node walk.mjs http://127.0.0.1:5185 截圖資料夾 [從第幾關開始，預設 1] [skip 略過第 5 關｜do 有做] [jitter 測速忽高忽低｜bias 測速固定偏高｜no] [cards 能點卡片就點卡片]
import { createWorker } from "./worker.mjs";
import { openChrome, sleep } from "./chrome.mjs";

const [base = "http://127.0.0.1:5185", out = ".", from = "1", fifth = "do", sensed = "", how = ""] = process.argv.slice(2);
const sense = sensed === "no" ? "" : sensed;
const chrome = await openChrome(), page = await chrome.page(`${base}/`);
let number = Number(from) * 2;
const shot = async (name) => page.shot(`${out}/${String(number++).padStart(2, "0")}_${name}.png`);
const written = new Set(), worker = createWorker(page, base, { cards: how === "cards", shots: async (name) => { if (!written.has(name)) { written.add(name); await sleep(300); await shot(name); } } });
const NAMES = ["連線", "手動", "鏡頭", "手臂", "靜態夾取", "辨識", "時間", "動態夾取"];
const wanted = { 鏡頭: (now) => now.main?.label === "存好" || now.count.startsWith("8/8"), 手臂: (now) => now.aim, 靜態夾取: (now) => now.main?.label.startsWith("吸到"), 辨識: (now) => now.main?.label === "正在看", 時間: (now) => now.minis.length && now.main?.label === "很穩，存起來", 動態夾取: (now) => now.minis.some((one) => one.includes("混放")) && now.main?.label === "結束" };
let failed = null;
try {
  console.log("第一眼", JSON.stringify(await worker.look()).slice(0, 300));
  const names = await page.run(() => [...document.querySelectorAll(".path-dot")].map((one) => one.dataset.name));
  console.log(names.join("、"));
  const started = Date.now();
  for (const [index, name] of names.slice(0, 8).entries()) {
    if (index + 1 < Number(from)) continue;
    const began = Date.now();
    let taken = false;
    if (name === "靜態夾取" && fifth === "skip") {
      await sleep(600); await shot("5_可以略過");
      await page.click(".side-button", { text: "略過" }); await sleep(600);
      const now = await worker.look(), mark = await page.run(() => document.querySelectorAll(".path-dot")[4].getAttribute("aria-label"));
      if (now.stage !== "辨識" || !mark.includes("已略過")) throw new Error(`略過後在 ${now.stage}，圖示 ${mark}`);
      console.log(`✔ 第 5 關略過：${mark}`); await shot("5_略過了");
      continue;
    }
    if (name === "動態夾取" && sense) await fetch(`${base}/api/v4/do/sim.fault`, { method: "POST", headers: { "content-type": "application/json", "x-v4": "1" }, body: JSON.stringify({ id: `s${Math.random()}`, args: { key: `sense.${sense}` } }) }).then(async (got) => console.log("測速", sense, await got.json()));
    await worker.go((now) => now.stage === name && now.result.includes(index === 0 ? "已連線" : "通過") && !now.result.includes("不算") && ["下一關", "到展示網"].includes(now.main?.label), {
      limit: 3000, on: async (now) => { if (!taken && wanted[name]?.(now)) { taken = true; await sleep(500); await shot(`${index + 1}_${name}`); } return false; } });
    await shot(`${index + 1}_${name}_通過`);
    console.log(`✔ 第 ${index + 1} 關 ${name}（${((Date.now() - began) / 1000).toFixed(0)} 秒）`);
    await page.click("button.main");
    await sleep(500);
  }
  console.log(`八關共 ${((Date.now() - started) / 60000).toFixed(1)} 分鐘`);
  // ---- 展示 ----
  const view = await chrome.page(`${base}/#show`);
  await worker.go((now) => now.main?.label === "結束", { limit: 120 });
  await sleep(75000);
  await shot("展示運轉_工作台");
  await view.shot(`${out}/${String(number++).padStart(2, "0")}_展示網.png`);
  await page.click("button.main", { text: "結束" });
  await worker.go(async (now) => now.main?.label === "開始運轉" || (await worker.state()).dynamic === null, { limit: 90, on: async () => { await sleep(500); return true; } });
  await sleep(4000);
  const truth = await worker.show(), web = await view.run(() => document.querySelector(".showpage").innerText.replace(/\s+/g, " "));
  await view.shot(`${out}/${String(number++).padStart(2, "0")}_展示網_結束.png`);
  console.log("後端", JSON.stringify({ counts: truth.counts, arms: truth.arms, boxes: truth.boxes, missed: truth.missed, issues: truth.issues }));
  console.log("展示網", web);
  console.log("測速", truth.items.map((one) => one.speed).join(" "), "過頭 mm", truth.items.filter((one) => one.arm).map((one) => one.fake?.gap).join(" "));
  console.log("展示網錯誤", view.errors);
  const total = truth.counts.ok + truth.counts.ng + truth.counts.unknown, boxes = Object.values(truth.boxes).reduce((a, b) => a + b, 0), held = truth.items.filter((one) => one.steps?.length);
  if (total < 5 || !boxes) throw new Error("展示時沒有東西");
  if (truth.missed.speed_mismatch || held.some((one) => !one.fake?.held)) throw new Error("定速卻跳過或沒吸到");
  if (view.errors.length) throw new Error("展示網有錯誤");
} catch (error) { failed = error; console.log("✘", error.stack); await shot("卡住").catch(() => {}); }
console.log("主控台錯誤", page.errors);
chrome.close();
process.exit(failed ? 1 : 0);
