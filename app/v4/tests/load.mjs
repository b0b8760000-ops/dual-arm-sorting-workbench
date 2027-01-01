// 載入測過的：按鈕在哪、面板長怎樣、載入後快速核對、沒過只重做那一支。node tests/load.mjs 網址 截圖資料夾
import { mkdirSync } from "node:fs";
import { createWorker } from "./worker.mjs";
import { openChrome, sleep } from "./chrome.mjs";

const [base, out] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const chrome = await openChrome({ width: 1366, height: 768 }), page = await chrome.page(base), worker = createWorker(page, base);
let failed = null;
const check = (name, ok, more = "") => { console.log(ok ? "✔" : "✘", name, more); if (!ok) throw new Error(name); };
const fault = (key) => fetch(`${base}/api/v4/do/sim.fault`, { method: "POST", headers: { "content-type": "application/json", "x-v4": "1" }, body: JSON.stringify({ id: `f${Math.random()}`, args: { key } }) });
const progress = async () => (await (await fetch(`${base}/api/v4/hello`)).json()).progress;
const stage = async (name) => { await page.run((want) => document.querySelector(`.path-dot[data-name="${want}"]`).click(), name); await sleep(900); };
const words = (css) => page.run((find) => [...document.querySelectorAll(find)].filter((one) => one.getClientRects().length).map((one) => one.innerText.trim().replace(/\s+/g, " ")), css);
/** 有沒有超出畫面、字被切掉、蓋到誤差那一排、按鈕互相蓋到。 */
const layout = () => page.run(() => {
  const seen = (css) => [...document.querySelectorAll(css)].filter((one) => one.getClientRects().length), box = (one) => one.getBoundingClientRect();
  const hit = (a, b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5, name = (one) => `${one.className}:${one.innerText.slice(0, 12)}`;
  const cut = seen(".dock > *, .side-button, .group-panel, .tool-card, .tool-card footer *").filter((one) => { const b = box(one); return b.left < -0.5 || b.top < -0.5 || b.right > innerWidth + 0.5 || b.bottom > innerHeight + 0.5; }).map(name);
  const squeezed = seen(".main, .main span, .side-button, .soft, .group, .group-name, .why, .plan-row, .group-panel").filter((one) => one.scrollWidth > one.clientWidth + 1 && getComputedStyle(one).display !== "inline").map(name);
  const bar = document.querySelector(".errors"), over = bar ? seen(".dock > *, .side-button, .tool-card, .toast").filter((one) => hit(box(one), box(bar))).map(name) : [];
  const blocks = seen(".dock > *, .dock-extra > *, .tool-card, .tools, .pip, .tag, .results > *, .toast"), pairs = [];
  blocks.forEach((a, i) => blocks.slice(i + 1).forEach((b) => { if (!a.contains(b) && !b.contains(a) && hit(box(a), box(b))) pairs.push(`${name(a)}×${name(b)}`); }));
  return [...cut.map((one) => `超出 ${one}`), ...squeezed.map((one) => `擠 ${one}`), ...over.map((one) => `蓋到誤差 ${one}`), ...pairs.map((one) => `重疊 ${one}`)];
});
const shot = async (name) => { await sleep(500); await page.shot(`${out}/${name}.png`); const wrong = await layout(); check(`${name}：沒有遮擋、溢出`, !wrong.length, wrong.join("｜")); };
const chip = () => page.click(".group-chip");
try {
  await sleep(2500);
  // 每一關：沒開始才有按鈕；第 1、5 關沒有
  const worked = [];
  for (const [name, want] of [["連線", false], ["手動", true], ["鏡頭", true], ["手臂", true], ["靜態夾取", false], ["辨識", true], ["時間", true], ["動態夾取", true], ["展示網", false]]) {
    await stage(name);
    if (((await words(".side-button")).includes("載入測過的")) !== want) worked.push(name);
  }
  check("按鈕只在第 2、3、4、6、7、8 關", !worked.length, worked.join());
  await stage("連線");
  await worker.go((now) => now.stage === "連線" && now.main?.label === "下一關", { limit: 200 });
  await stage("鏡頭"); await sleep(1500);
  await shot("1_還沒開始的關");
  await page.click(".side-button", { text: "載入測過的" }); await sleep(300);
  check("直接到載入畫面", (await words(".group-panel h2")).join() === "載入哪一組,載入到第幾關" && (await words(".group-panel [aria-pressed=true] strong")).join() === "原本");
  await page.click(".soft", { text: "先不要" }); await sleep(200);
  check("先不要：面板收起來", !(await words(".group-panel")).length);
  // 做到一半：量好鐵邊，再從左上角載入
  await page.click("button.main", { text: "開始" }); await sleep(900);
  await page.click("button.main", { text: "記下來" }); await sleep(900);
  await chip(); await sleep(300);
  await shot("2_校正面板");
  await page.click(".soft", { text: "載入測過的" }); await sleep(300);
  await shot("3_載入哪一組");
  await page.click(".theme-flip"); await chip(); await page.click(".soft", { text: "載入測過的" }); await shot("4_載入哪一組_深色");
  await page.click(".theme-flip"); await chip(); await page.click(".soft", { text: "載入測過的" }); await sleep(200);
  const picked = () => words(".load-stages [aria-pressed=true]");
  check("預設到展示頁", (await picked()).join() === "手動,鏡頭,手臂,辨識,時間,展示頁", (await picked()).join());
  await page.click(".load-stages button", { text: "手臂" }); await sleep(200);
  check("點手臂：載入到手臂", (await picked()).join() === "手動,鏡頭,手臂" && (await words(".group-panel .soft.dark")).join() === "不核對，直接用到手臂", (await words(".group-panel .soft.dark")).join());
  await shot("14_選載入到哪");
  await page.click(".load-stages button", { text: "時間" }); await sleep(200);
  await page.click(".soft", { text: "載入，再核對" }); await sleep(500);
  const now = await worker.look();
  check("載入好：停在這一關，變成沿用上次", now.stage === "鏡頭" && now.main.label === "沿用上次" && now.toast.startsWith("載入好了"), JSON.stringify([now.main, now.toast]));
  await shot("5_載入後");
  await sleep(600);
  const rows = (await progress()).stages;
  check("都要核對，鐵邊留著", ["manual", "camera", "arm", "vision", "timing"].every((id) => rows[id].status === "recheck") && rows.camera.last.data.edge.near === 62 && rows.arm.last.data.right.source === "original" && rows.dynamic.last === null);

  // 第 2、3 關沿用；左鏡頭第一次故意沒過
  await stage("手動");
  await worker.go((one) => one.stage === "鏡頭", { limit: 60 });
  await fault("bump.left");
  await worker.go((one) => one.main?.label === "先核對下一台", { limit: 120 });
  await shot("6_鏡頭沒過");
  await worker.go((one) => one.main?.label === "只重做左鏡頭", { limit: 120 });
  await shot("7_鏡頭只重做一台");
  await page.click(".side-button", { text: "再核對" }); await sleep(600);
  await worker.go((one) => one.stage === "手臂", { limit: 120 });
  check("三台都核對過才通過", (await progress()).stages.camera.status === "passed");

  // 核對到一半換組再回來：核對過的不算；高度不對那一支要重做
  await worker.go((one) => one.main?.label === "存好，換左臂", { limit: 200 });
  await page.click("button.main"); await sleep(700);
  await chip(); await page.click(".group", { text: "原本" }); await page.click(".soft.dark", { text: "切到" }); await sleep(900);
  check("換了一組：核對卡收起來", (await worker.look()).main?.label === "沿用上次", (await worker.look()).main?.label);
  await chip(); await page.click(".group", { text: "新的 1" }); await page.click(".soft.dark", { text: "切到" }); await sleep(900);
  await page.click("button.main", { text: "沿用上次" }); await sleep(900);
  await worker.go((one) => one.main?.label === "十字和高度都對", { limit: 120 });
  await sleep(800); await shot("12_核對高度");
  await page.click(".side-button", { text: "高度不對" }); await sleep(500);
  await shot("13_高度不對");
  check("高度不對：先核對另一支", (await worker.look()).main?.label === "先核對另一支");
  await stage("鏡頭"); await stage("手臂"); await sleep(400);
  // 第 4 關：右臂故意沒過 → 核對左臂 → 只重做右臂
  await fault("check.right");
  await worker.go((one) => one.main?.label === "先核對另一支", { limit: 200 });
  await shot("8_右臂沒過");
  await worker.go((one) => one.main?.label === "只重做右臂", { limit: 200 });
  await shot("9_只重做右臂");
  await page.click(".theme-flip"); await shot("9_只重做右臂_深色"); await page.click(".theme-flip");
  await page.click("button.main", { text: "只重做右臂" }); await sleep(1200);
  const redo = (await progress()).stages.arm;
  check("左臂留著，只剩右臂要做", redo.status === "todo" && JSON.stringify(redo.data) === JSON.stringify({ left: { source: "original" } }) && redo.steps["left.place"] === "done" && !redo.steps["right.points"]);
  await shot("10_重做右臂");
  await worker.go((one) => one.stage === "手臂" && one.main?.label === "下一關", { limit: 900 });
  const done = (await progress()).stages.arm;
  check("第 4 關完成：左臂用原本的，右臂是新的", done.status === "passed" && done.data.left.source === "original" && done.data.right.points.length >= 5 && !done.data.right.source);
  await shot("11_手臂完成");
  // 進度不一樣：手臂自己量過、鏡頭重做中，要先講會換掉
  await stage("鏡頭"); await page.click(".side-button", { text: "重做" }); await sleep(900);
  await page.click(".group-chip"); await page.click(".soft", { text: "載入測過的" }); await sleep(300);
  check("會換掉自己量的：先講", (await words(".group-panel .tip")).join().startsWith("你量的會換掉") && (await words(".group-panel .tip")).join().includes("手臂"), (await words(".group-panel .tip")).join());
  await shot("15_進度不一樣");
  await page.click(".soft", { text: "先不要" });
  check("主控台沒有錯誤", page.errors.filter((one) => !one.includes("404")).length === 0, page.errors.join("|").slice(0, 300));
} catch (error) { failed = error; console.log("✘", error.stack, JSON.stringify(await worker.look()).slice(0, 900)); await page.shot(`${out}/卡住.png`).catch(() => {}); }
chrome.close();
process.exit(failed ? 1 : 0);
