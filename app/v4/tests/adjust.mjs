// 右側「調整」：模式、模型、信心值、提前量；空跑不開吸盤；運轉中改提前量下一件就用；另開視窗。node tests/adjust.mjs 網址 截圖資料夾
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
  check("右側有四個按鈕", (await words(".tools button")).length === 4);
  await sleep(3300); await open();
  check("提前量照載入的", (await page.run(() => [...document.querySelectorAll(".lead-row input")].map((one) => one.value).join())) === "2.6,2.1");
  await shot("2_展示頁打開");
  await plus("right", -1, 20);
  check("右臂少 1 秒，左臂不變，馬上存", JSON.stringify(await lead()) === JSON.stringify({ right: 1.1, left: 2.6 }), JSON.stringify(await lead()));
  await page.click(".theme-flip"); await sleep(500); await shot("3_深色"); await page.click(".theme-flip"); await sleep(300);
  for (let n = 0; n < 60 && await page.run(() => document.querySelector(".adjust-body select").disabled); n += 1) await sleep(1000);
  const models = await page.run(() => [...document.querySelectorAll(".adjust-body option")].map((one) => one.value));
  if (models.length > 1) {
    const other = await page.run(() => { const box = document.querySelector(".adjust-body select"), next = [...box.options].find((one) => one.value !== box.value).value; Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value").set.call(box, next); box.dispatchEvent(new Event("change", { bubbles: true })); return next; });
    for (let n = 0; n < 40 && (await progress()).stages.vision.data?.model !== other && !(await words(".adjust-body .tip.bad")).length; n += 1) await sleep(1000);
    const said = await words(".adjust-body .tip.bad");
    check("換好後選單顯示新的", said.length === 1 || await page.run(() => document.querySelector(".adjust-body select").value) === other);
    check("換模型：換好了，或說清楚為什麼不行", (await progress()).stages.vision.data?.model === other || said.length === 1, said.join());
  } else console.log("只有一個模型，不測換模型");
  if (process.env.V4_MODELS) { // 匯入：放著 我的模型.pt、少一類.pt、壞掉.pt 的資料夾
    const now = () => page.run(() => { const box = document.querySelector(".adjust-body select"); return [box.selectedOptions[0]?.text, box.options.length]; });
    const bring = async (name) => {
      const { result } = await page.send("Runtime.evaluate", { expression: 'document.querySelector(".model-row input[type=file]")' });
      await page.send("DOM.setFileInputFiles", { files: [`${process.env.V4_MODELS}/${name}`], objectId: result.objectId });
      await sleep(400);
      for (let n = 0; n < 90 && await page.run(() => document.querySelector(".adjust-body select").disabled); n += 1) await sleep(1000);
      await sleep(400);
      return [await now(), (await words(".adjust-body .tip.bad")).join(), (await words(".adjust-body .tip.good")).join()];
    };
    const first = await now(), broken = await bring("壞掉.pt"), short = await bring("少一類.pt");
    check("壞檔、少一類：說清楚，沒加進來，還是用原來的", broken[1].includes("打不開") && short[1].includes("橡皮擦") && JSON.stringify(short[0]) === JSON.stringify(first), JSON.stringify([broken, short]));
    await shot("3_匯入沒過");
    const good = await bring("我的模型.pt");
    check("匯入好的：加進清單、直接換上、存了", good[0][0] === "我的模型" && good[0][1] === first[1] + 1 && good[2].includes("已換上") && (await progress()).stages.vision.data?.model === "我的模型", JSON.stringify(good));
    await shot("3_匯入好了");
    const again = await bring("我的模型.pt");
    check("同一個再匯入：不會多一個", again[0][1] === good[0][1] && again[2].includes("本來就有"), JSON.stringify(again));
  }
  await page.click(".adjust-body .seg button", { text: "空跑" }); await sleep(300); await shot("4_選空跑"); await close();
  check("按鈕跟著換", (await worker.look()).main.label === "開始空跑");
  await worker.go((one) => one.main?.label === "結束", { limit: 120 });
  let run = await worker.show();
  check("空跑：不開吸盤，用新的提前量", run.run.mode === "dry" && run.run.live === false && run.values.lead.right === 1.1, JSON.stringify([run.run, run.values.lead]));
  await open();
  check("運轉中：模型鎖住，模式、提前量可以改", await page.run(() => document.querySelector(".adjust-body select").disabled && !document.querySelector(".adjust-body .seg button").disabled && !document.querySelector(".lead-row .icon-button").disabled));
  await plus("left", -1, 10);
  let waited = 0;
  for (run = await worker.show(); waited < 10 && !(run.values.lead.left === 2.1 && (await lead()).left === 2.1); waited += 1) { await sleep(1000); run = await worker.show(); }
  console.log("送到要多等幾秒", waited);
  check("運轉中改左臂：馬上換，也存了", run.values.lead.left === 2.1 && (await lead()).left === 2.1, JSON.stringify([run.values.lead, await lead(), await page.run(() => [...document.querySelectorAll(".lead-row input")].map((one) => one.value))]));
  await page.click(".adjust-body .seg button", { text: "左右" }); await sleep(300);
  await plus("right", 1, 6);
  for (let n = 0; n < 10 && (await worker.show()).values.side.right !== 3; n += 1) await sleep(500);
  run = await worker.show();
  check("左右：右臂加 3 mm，運轉中就換也存了，提前量不變", JSON.stringify([run.values.side, (await progress()).stages.dynamic.data.side, run.values.lead]) === JSON.stringify([{ right: 3, left: 0 }, { right: 3, left: 0 }, { right: 1.1, left: 2.1 }]), JSON.stringify([run.values.side, run.values.lead]));
  await shot("5_左右"); await page.click(".adjust-body .seg button", { text: "提前量" }); await sleep(300);
  await shot("5_運轉中"); check("調整開著也按得到結束", (await worker.look()).main?.label === "結束");
  await close(); await page.click("#tool-camera"); await sleep(1500); await shot("6_鏡頭_另開視窗");
  await page.click(".tool-card.camera footer .soft", { text: "另開視窗" }); await sleep(4000);
  const blinks = await page.run(async () => { let hidden = 0; for (let n = 0; n < 400; n += 1) { const image = document.querySelector(".big-hole .live-image"); if (!image || image.style.visibility === "hidden" || document.querySelector(".big-hole .live-cover")) hidden += 1; await new Promise((done) => setTimeout(done, 20)); } return hidden; });
  check("鏡頭放大 8 秒，畫面沒有斷", blinks === 0, blinks);
  const seen = execFileSync("powershell", ["-NoProfile", "-Command", "(Get-Process | Where-Object { $_.MainWindowTitle -eq 'V4 main camera' }).Count"]).toString().trim();
  check("桌面真的跳出主鏡頭視窗", seen === "1", seen);
  const quiet = (await worker.show()).quiet;
  check("另開視窗後，辨識照跑", quiet < 2 && (await worker.state()).dynamic !== null, quiet);
  await page.click(".tool-card.camera header .icon-button"); await sleep(400);
  for (let n = 0; n < 120 && (await worker.show()).arms.right.done + (await worker.show()).arms.left.done < 1; n += 1) await sleep(1000);
  run = await worker.show();
  check("空跑有走完一件，沒有出錯", run.arms.right.done + run.arms.left.done >= 1 && !run.issues.length, JSON.stringify([run.arms, run.issues]));
  await page.click("button.main", { text: "結束" });
  for (let n = 0; n < 90 && (await worker.state()).dynamic; n += 1) await sleep(1000);
  check("結束後還是能直接再開", (await progress()).stages.dynamic.status === "passed" && (await worker.look()).main?.label === "開始空跑");
  for (let round = 1; round <= 2; round += 1) { // 不回原點，直接再開
    await worker.go((one) => one.main?.label === "結束", { limit: 120 });
    await sleep(12000);
    run = await worker.show();
    const arms = (await worker.state()).arms;
    check(`第 ${round} 次直接再開：手臂沒有停住`, !run.issues.length && arms.right.home === "yes" && arms.left.home === "yes", JSON.stringify([run.issues, arms.right.home, arms.left.home]));
    await page.click("button.main", { text: "結束" });
    for (let n = 0; n < 90 && (await worker.state()).dynamic; n += 1) await sleep(1000);
  }
  { // 結束後的展示網：還看得到四道的線，也寫清楚沒在辨識
    const yellow = await page.run(async () => {
      const count = async (more) => { const image = new Image(); image.src = `/api/v4/cameras/main.jpg?n=${Math.random()}${more}`; await image.decode(); const box = document.createElement("canvas"); box.width = image.width; box.height = image.height; const pen = box.getContext("2d"); pen.drawImage(image, 0, 0); const { data } = pen.getImageData(0, 360, image.width, 1); let n = 0; for (let k = 0; k < data.length; k += 4) if (data[k] > 170 && data[k + 1] > 140 && data[k + 2] < 110) n += 1; return n; };
      return [await count(""), await count("&lines=1")];
    });
    check("沒在運轉：展示網的主鏡頭有畫線，工作台的沒有", yellow[0] === 0 && yellow[1] >= 5, yellow.join());
    const wall = await chrome.page(`${base}/#show`); await sleep(3500);
    if (!(await wall.run(() => Boolean(document.querySelector(".show-panel.camera"))))) { await wall.run(() => [...document.querySelectorAll(".show-button")].find((one) => one.innerText.includes("鏡頭")).click()); await sleep(2500); }
    await wall.shot(`${out}/7_展示網_結束後.png`);
    check("展示網寫著沒在辨識", await wall.run(() => document.querySelector(".show-panel.camera em").innerText.includes("沒在辨識")));
    await wall.close();
  }
  await open(); await page.click(".adjust-body .seg button", { text: "只看" }); await close();
  await worker.go((one) => one.main?.label === "結束", { limit: 120 });
  check("只看：手臂不動", (await worker.show()).run.mode === "check" && !(await worker.show()).active.length);
  await page.click("button.main", { text: "結束" });
  for (let n = 0; n < 60 && (await worker.state()).dynamic; n += 1) await sleep(1000);
  check("主控台沒有錯誤", page.errors.filter((one) => !one.includes("404")).length === 0, page.errors.join("|").slice(0, 300));
} catch (error) { failed = error; console.log("✘", error.stack, JSON.stringify(await worker.look()).slice(0, 900)); await page.shot(`${out}/卡住.png`).catch(() => {}); }
chrome.close();
process.exit(failed ? 1 : 0);
