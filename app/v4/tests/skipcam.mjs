// 載入的左、右鏡頭可以略過核對：按了先問、主鏡頭不能略過、靜態夾取前要補核對。node tests/skipcam.mjs 網址 截圖資料夾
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
  const has = async (word) => (await words(".side-button")).includes(word), ask = () => words(".skip-ask header strong"), mini = () => page.run(() => [...document.querySelectorAll(".minis li")].map((one) => one.className));
  await stage("連線");
  await worker.go((now) => now.stage === "連線" && now.main?.label === "下一關", { limit: 200 });
  await stage("鏡頭"); await sleep(1200);
  await page.click(".side-button", { text: "載入測過的" }); await sleep(300);
  await page.click(".load-stages button", { text: "時間" }); await page.click(".soft", { text: "載入，再核對" }); await sleep(600);
  await stage("手動");
  await worker.go((one) => one.stage === "鏡頭" && one.main?.label === "拍一張", { limit: 90 });
  check("主鏡頭沒有略過", !(await has("略過")));
  await shot("1_主鏡頭");
  // 主鏡頭故意沒過：左右略過後，要回來再核對主鏡頭，不能就這樣通過
  await fault("bump.main");
  await worker.go((one) => one.main?.label === "先核對下一台", { limit: 90 });
  await page.click("button.main", { text: "先核對下一台" }); await sleep(700);
  check("左鏡頭有略過", await has("略過"));
  await shot("2_左鏡頭");
  await page.click(".side-button", { text: "略過" }); await sleep(400);
  check("先跳提示", (await ask()).join() === "略過左鏡頭？" && (await progress()).stages.camera.status === "recheck", (await ask()).join());
  await shot("3_提示");
  await page.click(".skip-ask .side-button", { text: "先不要" }); await sleep(300);
  check("先不要：還在左鏡頭", !(await ask()).length && (await mini())[1] === "now");
  await page.click(".side-button", { text: "略過" }); await sleep(300);
  await page.click(".skip-ask .main", { text: "確定略過" }); await sleep(700);
  check("左鏡頭標成略過、換右鏡頭", (await mini()).slice(1).join() === "skipped,now", (await mini()).join());
  await shot("4_右鏡頭");
  await page.click(".side-button", { text: "略過" }); await sleep(300);
  await page.click(".skip-ask .main", { text: "確定略過" }); await sleep(800);
  check("主鏡頭沒過：回來再核對，還沒通過", (await progress()).stages.camera.status === "recheck" && (await mini())[0] === "now", (await mini()).join());
  await worker.go((one) => one.stage === "手臂", { limit: 120 });
  const row = (await progress()).stages.camera;
  check("主鏡頭過了就通過，記下沒核對的", row.status === "passed" && row.unchecked.join() === "left,right" && row.data.left.source === "original", JSON.stringify(row));
  check("誤差列寫略過", (await words(".errors .skip")).length === 2, (await words(".errors .skip")).join());
  await shot("5_過關後");
  await page.click(".theme-flip"); await sleep(500); await shot("6_過關後_深色"); await page.click(".theme-flip"); await sleep(400);
  // 後面照常；靜態夾取要先補核對
  await worker.go((one) => one.stage === "靜態夾取", { limit: 420 });
  const before = (await progress()).stages;
  check("第 4 關照常通過", before.arm.status === "passed");
  await worker.go((one) => one.stage === "靜態夾取" && one.main?.label === "去核對", { limit: 60 });
  await shot("7_靜態要先核對");
  await page.click("button.main", { text: "去核對" }); await sleep(900);
  const now = (await progress()).stages;
  check("回到鏡頭核對，手臂不用重做", now.camera.status === "recheck" && now.arm.status === "passed" && (await worker.look()).main?.label === "沿用上次", JSON.stringify([now.camera.status, now.arm.status, (await worker.look()).main]));
  await worker.go((one) => one.stage === "手臂" || one.stage === "靜態夾取", { limit: 160 });
  check("補核對完：沒有略過的了", (await progress()).stages.camera.status === "passed" && !(await progress()).stages.camera.unchecked && !(await words(".errors .skip")).length);
  await stage("靜態夾取");
  await worker.go((one) => one.stage === "靜態夾取" && one.main?.label === "放好了，找物品", { limit: 60 });
  check("靜態夾取可以開始", true);
} catch (error) { failed = error; console.log("✘", error.stack, JSON.stringify(await worker.look()).slice(0, 900)); await page.shot(`${out}/卡住.png`).catch(() => {}); }
chrome.close();
process.exit(failed ? 1 : 0);
