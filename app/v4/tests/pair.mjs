// 右臂雙道與運轉中換模式，從網頁操作。node tests/pair.mjs 網址 截圖資料夾
import { execFileSync } from "node:child_process";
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
  const open = async () => { await page.click("#tool-adjust"); await sleep(700); }, close = async () => { await page.click(".tool-card.adjust header .icon-button"); await sleep(400); };
  const plus = async (arm, sign, times) => { for (let n = 0; n < times; n += 1) await page.click(`.lead-row.arm-${arm} .icon-button:${sign > 0 ? "last-of-type" : "first-of-type"}`); await sleep(1200); };
  const lead = async () => (await progress()).stages.dynamic.data.lead, start = (label) => page.click("button.main", { text: label });
  await stage("連線");
  await worker.go((now) => now.stage === "連線" && now.main?.label === "下一關", { limit: 200 });
  await open(); await shot("1_連線時打開"); await close();
  await stage("鏡頭"); await sleep(1000);
  await page.click(".side-button", { text: "載入測過的" }); await sleep(400);
  await page.click(".group-panel .soft.dark", { text: "直接用" }); await sleep(300);
  await page.click(".skip-ask .main", { text: "都沒動過，直接用" }); await sleep(1200);
  const put = (pieces, only = false) => fetch(`${base}/api/v4/do/sim.place`, { method: "POST", headers: { "content-type": "application/json", "x-v4": "1" }, body: JSON.stringify({ id: `p${Math.random()}`, args: { pieces, only } }) });
  const said = () => page.run(() => document.body.innerText), body = () => page.run(() => { const one = document.querySelector(".adjust-body"); return one.scrollHeight - one.clientHeight; });
  /** 放一組，等右臂兩件都做完。模擬自己也會放東西，趕不上就再放一組。 */
  const group = async (want) => {
    for (let n = 0; n < 200; n += 1) {
      if (n % 90 === 0) { await put([{ lane: "L3", product: "tape", bad: true }], true); setTimeout(() => put([{ lane: "L4", product: "eraser", bad: true }]), 5500); }
      const now = await worker.show();
      if (now.issues.length || now.values.pair.done >= want) return now;
      await sleep(1000);
    }
    return worker.show();
  };
  const finish = async () => { await page.click("button.main", { text: "結束" }); for (let n = 0; n < 90 && (await worker.state()).dynamic; n += 1) await sleep(1000); };
  await sleep(3000); await open();
  check("平常是單件，沒有第 4 道那一欄", await page.run(() => document.querySelector(".pair-flip").getAttribute("aria-pressed") === "false" && ![...document.querySelectorAll(".adjust-body .seg button")].some((one) => one.innerText === "第 4 道")));
  const before = await body();
  await page.click(".pair-flip"); await sleep(300); await page.click(".adjust-body .seg button", { text: "第 4 道" }); await sleep(300);
  check("選雙道：多一欄第 4 道，只有右臂，0.5 秒", JSON.stringify(await page.run(() => [...document.querySelectorAll(".lead-row")].map((row) => [row.innerText.split("\n")[0], row.querySelector("input").value]))) === '[["右臂","0.5"]]');
  check("卡片沒有變長", (await body()) <= Math.max(0, before), [before, await body()].join());
  await plus("right", 1, 1);
  check("第 4 道存了", (await progress()).stages.dynamic.data.extra === 0.55, JSON.stringify((await progress()).stages.dynamic.data));
  await shot("1_選雙道"); await close();
  const pressed = () => page.run(() => [document.querySelector(".adjust-body .seg button[aria-pressed=true]").innerText.trim(), document.querySelector(".pair-flip").getAttribute("aria-pressed") === "true"].join());
  const settle = async (want) => { for (let n = 0; n < 45; n += 1) { const now = await worker.show(); if (!now.run.switching && want(now)) break; await sleep(500); } await sleep(900); return worker.show(); };
  const mode = (label) => page.click(".adjust-body .seg button", { text: label });
  await worker.go((one) => one.main?.label === "結束", { limit: 120 });
  let run = await worker.show();
  check("雙道不用先空跑，直接實吸", run.run.live && run.values.arm.right.lines.L4 - run.values.arm.right.lines.L3 > 300 && run.values.pair.extra === 0.55, JSON.stringify(run.values));
  const wall = await chrome.page(`${base}/#show`);
  run = await group(1); await wall.shot(`${out}/2_展示網_雙道.png`);
  check("實吸做完一組，沒有出錯", run.values.pair.done >= 1 && !run.issues.length, JSON.stringify([run.values.pair, run.arms, run.issues]));
  await open(); await page.click(".adjust-body .seg button", { text: "第 4 道" }); await plus("right", -1, 1);
  for (let n = 0; n < 10 && (await worker.show()).values.pair.extra !== 0.5; n += 1) await sleep(500);
  check("運轉中改第 4 道：馬上換；模型鎖住", (await worker.show()).values.pair.extra === 0.5 && await page.run(() => document.querySelector(".adjust-body select").disabled));
  await shot("3_運轉中");
  await mode("空跑"); await sleep(150); await page.shot(`${out}/4_換模式中.png`);
  run = await settle((now) => !now.run.live);
  check("運轉中換成空跑：不用結束，還是雙道", !run.run.live && run.run.endedAt === null && run.values.pair !== null && await pressed() === "空跑,true", await pressed());
  await page.click(".pair-flip"); run = await settle((now) => now.values.pair === null);
  check("運轉中關掉雙道", run.values.pair === null && await pressed() === "空跑,false", await pressed());
  await mode("只看"); run = await settle((now) => now.run.mode === "check");
  check("運轉中換成只看：手臂停下，鏡頭照看", !run.running.arm && run.running.vision && await pressed() === "只看,false", await pressed());
  await mode("實吸"); await sleep(400);
  check("從只看換成會動的：先確認人員", (await worker.show()).run.mode === "check" && await page.run(() => document.querySelector(".adjust-body .sure")?.innerText.includes("人員已離開")));
  await shot("5_先確認人員");
  await page.click(".adjust-body .sure"); run = await settle((now) => now.run.live && now.running.arm);
  check("確認後開始實吸，沒有出錯", run.run.live && run.running.arm && !run.issues.length && await pressed() === "實吸,false", JSON.stringify([run.run, run.issues]));
  await shot("6_換回實吸"); await close();
  await finish(); await wall.close();
  check("主控台沒有錯誤", page.errors.filter((one) => !one.includes("404")).length === 0, page.errors.join("|").slice(0, 300));
} catch (error) { failed = error; console.log("✘", error.stack, JSON.stringify(await worker.look()).slice(0, 900)); await page.shot(`${out}/卡住.png`).catch(() => {}); }
chrome.close();
process.exit(failed ? 1 : 0);
