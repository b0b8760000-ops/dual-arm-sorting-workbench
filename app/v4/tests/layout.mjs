// 誤差那一列有沒有蓋到東西、有沒有字被切掉：三種螢幕 × 第 3～8 關，用程式量。
// 用法：node layout.mjs http://127.0.0.1:5185 截圖資料夾
import { openChrome, sleep } from "./chrome.mjs";

const [base = "http://127.0.0.1:5185", out = "."] = process.argv.slice(2);
const SIZES = [[1366, 768], [1440, 900], [1920, 1080]], STAGES = ["鏡頭", "手臂", "靜態夾取", "辨識", "時間", "動態夾取"];
const NAMES = ["連線", "手動", ...STAGES, "展示網"];
let bad = 0, checked = 0;

const measure = () => {
  const seen = (css) => [...document.querySelectorAll(css)].filter((one) => one.getClientRects().length && getComputedStyle(one).visibility !== "hidden");
  const bar = document.querySelector(".errors");
  if (!bar) return { missing: true };
  const box = (one) => one.getBoundingClientRect(), hit = (a, b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5;
  const mine = box(bar), others = [".scene canvas", ".pip", ".dock > *", ".tag", ".results > *", ".toast", ".tool-card", ".tools", ".path-dot", ".group-chip", ".fake-chip", ".top h1", "button.main", ".side-button", ".warn", ".why"];
  const over = others.flatMap((css) => seen(css).filter((one) => hit(mine, box(one))).map(() => css));
  const { innerWidth: w, innerHeight: h } = window;
  const cut = seen(".errors div, .dock > *, .dock-extra > *, .side-button, .tool-card, .tool-card footer > *, .pip, .tools").filter((one) => { const b = box(one); return b.left < -0.5 || b.top < -0.5 || b.right > w + 0.5 || b.bottom > h + 0.5; }).map((one) => one.className || one.tagName);
  const squeezed = seen(".errors b, .errors dt, .main span, .side-button, .plan-row *, .panel strong, .under .tip, .big-error b").filter((one) => one.scrollWidth > one.clientWidth + 1 && getComputedStyle(one).display !== "inline").map((one) => `${one.className || one.tagName}:${one.innerText.slice(0, 14)}`);
  const pairs = [], blocks = seen(".pip, .dock > *, .dock-extra > *, .tool-card, .tools, .tag, .results > *, .toast");
  blocks.forEach((a, i) => blocks.slice(i + 1).forEach((b) => { if (!a.contains(b) && !b.contains(a) && hit(box(a), box(b))) pairs.push(`${a.className}×${b.className}`); }));
  const card = document.querySelector(".tool-card.stage"), inner = card && [...card.querySelectorAll(".tool-body, .stage-two")].map((one) => one.scrollHeight - one.clientHeight);
  return { over, cut, squeezed, pairs, scroll: inner?.filter((n) => n > 1) || [], values: seen(".errors dd b").map((one) => one.innerText), stage: card ? card.scrollHeight - card.clientHeight : 0 };
};

const chrome = await openChrome({ port: 9477 });
for (const [width, height] of SIZES) {
  const page = await chrome.page();
  await page.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
  await page.goto(`${base}/?data=fake`);
  await page.run(() => localStorage.clear()); // 三種尺寸共用同一個瀏覽器：上一輪過關的進度要清掉，不然「做」會拍成「通過」
  await page.goto(`${base}/?data=fake`);
  await sleep(1500);
  const look = async (name) => {
    const got = await page.run(measure); checked += 1;
    const wrong = got.missing || got.over.length || got.cut.length || got.squeezed.length || got.pairs.length || got.scroll.length || got.stage > 1;
    if (wrong) { bad += 1; console.log(`✘ ${width}×${height} ${name}`, JSON.stringify(got)); }
    await page.shot(`${out}/${width}_${name}.png`);
  };
  const press = async (text) => { await page.click(".fake-chip"); await sleep(150); await page.click(".fake-grid button", { text }); await sleep(300); await page.run(() => document.querySelector(".fake-panel") && document.querySelector(".fake-chip").click()); await sleep(300); };
  const go = async (name) => { await page.click(".path-dot", { index: NAMES.indexOf(name) }); await sleep(700); };
  // 還沒量：一關一關過，看每一關剛開始與做到一半
  await press("這關過"); await go("手動"); await press("這關過");
  if (await page.run(() => Boolean(document.querySelector(".errors")))) { bad += 1; console.log("✘ 第 2 關不該有誤差"); }
  for (const name of STAGES) {
    await go(name); await look(`${name}_開始前`);
    await page.click("button.main", { text: "開始" }); await sleep(900); if (await page.run(() => Boolean(document.querySelector(".result.ok")))) { bad += 1; console.log(`✘ ${width}×${height} ${name}_做 拍到的是「通過」`); } await look(`${name}_做`);
    if (name === "鏡頭") { // 主、左、右鏡頭：拍了、點完、算出來
      await fake(page, { id: "camera", steps: { edge: "done", lanes: "done" }, data: { edge: { near: 62, far: 362, total: 374, from: "rail", zero: "inner" }, lanes: { L4: [50, 117.5], L3: [117.5, 175.5], L2: [237.5, 295], L1: [295, 350] } } });
      await go("鏡頭"); await sleep(900);
      for (const id of ["主鏡頭", "左鏡頭", "右鏡頭"]) {
        await page.click("button.main", { text: "拍一張" }); await sleep(900); await look(`鏡頭_${id}_拍好`);
        await marks(page, { 主: "main", 左: "left", 右: "right" }[id[0]]);
        await look(`鏡頭_${id}_點完`);
        if (width === 1366 && id === "左鏡頭") { // 重拍：沒動的點留著；紙動過的那一點要清掉重點
          const count = () => page.run(() => document.querySelector(".tool-card header .chip")?.innerText.trim());
          const again = async () => { await page.click(".side-button", { text: "重拍" }); await sleep(4500); return count(); };
          const same = await again(); if (same !== "8/8") { bad += 1; console.log("✘ 重拍，紙沒動，點不該不見", same); }
          await page.click(".fake-chip"); await sleep(200);
          await page.click('button[aria-label^="十字紙歪了：左"]');
          await page.click(".fake-chip"); await sleep(200);
          const moved = await again(); await look("鏡頭_左鏡頭_紙動過"); if (moved !== "7/8") { bad += 1; console.log("✘ 重拍，有一張紙動過，那一點要清掉", moved); }
          await again(); await marks(page, "left", ["4"]);
        }
        await page.click("button.main", { text: "算誤差" }); await sleep(1100); if (!(await page.run(() => Boolean(document.querySelector(".big-error"))))) { bad += 1; console.log(`✘ ${width} ${id} 沒有算出誤差`); } await look(`鏡頭_${id}_誤差`);
        await page.click("button.main", { text: "存好" }); await sleep(1000);
      }
      await sleep(600);
    } else await press("這關過");
    await sleep(500); await look(`${name}_通過`);
  }
  await go("靜態夾取");
  for (const id of ["鏡頭"]) { await page.click(".tools button", { text: id }); await sleep(900); for (const one of ["主鏡頭", "左鏡頭"]) { await page.click(".seg button", { text: one }); await sleep(700); await look(`放大_${one}`); } await page.click(".tools button", { text: id }); }
  await page.click(".tools button", { text: "手動" }); await sleep(700); await look("手動卡");
  await go("展示網"); if (await page.run(() => Boolean(document.querySelector(".errors")))) { bad += 1; console.log("✘ 展示網不該有誤差"); }
  if (page.errors.length) { bad += 1; console.log("✘ 主控台", page.errors); }
  await page.close();
}
/** 把假資料的進度改成做到某一步，再重新整理。 */
async function fake(page, { id, ...patch }) {
  await page.run((key, more) => { const saved = JSON.parse(localStorage.getItem("robotarm-v4.progress")); Object.assign(saved.stages[key], { status: "todo", ...more }); window.__next = JSON.stringify(saved); }, id, patch);
  await page.run(() => { const next = window.__next; addEventListener("pagehide", () => localStorage.setItem("robotarm-v4.progress", next)); localStorage.setItem("robotarm-v4.progress", next); location.reload(); }).catch(() => {});
  await sleep(2500);
  for (let i = 0; i < 60; i += 1) { // 重新連線卡：照著按
    const done = await page.run(() => { const again = document.querySelector(".again"); if (!again) return true; [...document.querySelectorAll("button.card.check[aria-pressed=false]")].forEach((one) => one.click()); const main = document.querySelector(".dock button.main:not([aria-disabled])"); main?.click(); return false; });
    if (done) break;
    await sleep(500);
  }
}
async function marks(page, id, only = null) {
  const { frameOf, project } = await import("../../../web/src/scene/lens.js"), { CAMERA_CROSSES } = await import("../../../web/src/flow/targets.js"), [wide, high] = frameOf(id);
  for (const one of [...CAMERA_CROSSES[id].fit, ...CAMERA_CROSSES[id].check]) {
    if (only && !only.includes(one.id)) continue;
    const [u, v] = project(id, [one.x, one.y]), box = await page.run(() => { const { left, top, width, height } = document.querySelector(".stage-hole").getBoundingClientRect(); return { left, top, width, height }; });
    await page.mouse(box.left + (u / wide) * box.width, box.top + (v / high) * box.height); await sleep(260);
  }
}
console.log(`${checked} 個畫面，${bad} 個有問題`);
chrome.close();
process.exit(bad ? 1 : 0);
