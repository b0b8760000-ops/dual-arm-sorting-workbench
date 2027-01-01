// 出事的時候：斷線、報警、少一台鏡頭、連按、沒確認、超出範圍、結束逾時、資料中斷、後端重開、換組再切回。
// 用法：node trouble.mjs 埠 資料夾（八關都過的那一份） 截圖資料夾
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createWorker } from "./worker.mjs";
import { openChrome, sleep } from "./chrome.mjs";

const [port = "5187", data, out = "."] = process.argv.slice(2), base = `http://127.0.0.1:${port}`, here = fileURLToPath(new URL("..", import.meta.url));
let server = null, number = 1;
async function start() {
  server = spawn(`${here}/../.venv-web/Scripts/python.exe`, ["server.py", "--port", port, "--data", data], { cwd: here, stdio: ["ignore", "inherit", "inherit"], env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1", PYTHONUTF8: "1", V4_DEVICES: "" } });
  for (let i = 0; i < 80; i += 1) { try { await (await fetch(`${base}/api/v4/hello`)).json(); return; } catch { await sleep(250); } }
  throw new Error("後端沒開起來");
}
const stop = async () => { const gone = new Promise((done) => server.once("exit", done)); server.kill(); await gone; };
const call = async (name, args = {}) => (await fetch(`${base}/api/v4/do/${name}`, { method: "POST", headers: { "content-type": "application/json", "x-v4": "1" }, body: JSON.stringify({ id: `t${Math.random()}`, page: (await (await fetch(`${base}/api/v4/hello`)).json()).state.page, args }) })).json();
const same = (a, b, what) => { if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error(`${what}：${JSON.stringify(a)} ≠ ${JSON.stringify(b)}`); };
const must = (ok, what) => { if (!ok) throw new Error(what); };

await start();
const chrome = await openChrome({ port: 9466 }), page = await chrome.page(`${base}/`), worker = createWorker(page, base, { log: () => {} });
const shot = async (name) => page.shot(`${out}/${String(20 + number++).padStart(2, "0")}_${name}.png`);
const results = [];
const go = (name) => page.click(".path-dot", { index: ["連線", "手動", "鏡頭", "手臂", "靜態夾取", "辨識", "時間", "動態夾取", "展示網"].indexOf(name) });
const until = async (test, what, limit = 60) => { for (let i = 0; i < limit * 5; i += 1) { const now = await worker.look(); if (await test(now)) return now; await sleep(200); } throw new Error(`沒等到：${what} ${JSON.stringify(await worker.look())}`); };
const ready = async () => { const { arms, claimed } = await worker.state(); return claimed && arms.right.home === "yes" && arms.left.home === "yes"; };
const linked = async () => (await ready()) && !(await page.run(() => Boolean(document.querySelector(".card.arm-left, .fail-row"))));
async function test(name, job) {
  const began = Date.now();
  try { await job(); results.push([true, name]); console.log(`✔ ${name}（${((Date.now() - began) / 1000).toFixed(0)} 秒）`); }
  catch (error) { results.push([false, name]); console.log(`✘ ${name}`, error.stack.slice(0, 900)); await shot(`沒過_${number}`).catch(() => {}); await worker.go(linked, { limit: 60 }).catch(() => {}); }
}

await test("後端剛開：停在原本那一關、要重新連線，連好接著做", async () => {
  const now = await until((one) => one.stage, "畫面");
  must((await page.run(() => document.querySelectorAll(".path-dot.ok, .path-dot.skipped").length)) >= 7, "進度沒了");
  const stage = now.stage;
  await shot(`重開_停在${stage}`);
  if (stage === "展示網") { await go("手動"); }
  await sleep(500);
  await worker.go(linked, { limit: 90 });
  must(await ready(), "沒連上");
});
await test("少一台鏡頭：說是哪一台，插好就過", async () => {
  await call("sim.fault", { key: "camera.left" });
  await go("手動"); await page.click(".tools button", { text: "連線" });
  await sleep(400);
  await page.click(".tool-card button", { text: "重新掃描" });
  await sleep(200);
  await page.click(".ask .dark");
  await until(async (one) => { if (one.checks) await worker.act(one); else if (one.main && !one.main.busy && !one.why.some((why) => why.includes("左鏡頭"))) await worker.act(one); return one.why.some((why) => why.includes("左鏡頭")); }, "左鏡頭沒畫面", 60);
  await shot("少一台鏡頭");
  must((await worker.state()).cameras.right.state === "ok", "其他鏡頭要是好的");
  await call("sim.fault", { key: "camera.left", on: false });
  await worker.go(linked, { limit: 90 });
});
await test("連按十下只走一步；沒確認、超出範圍都不動", async () => {
  await page.click(".tools button", { text: "手動" });
  await sleep(500);
  const before = (await worker.state()).arms.right.xyz;
  same((await call("jog", { arm: "right", dir: "+Z", step: 5, speed: 20 })).failures[0].code, "not-confirmed", "沒確認");
  same((await call("moveTo", { arm: "left", xyz: { x: 281, y: 0, z: 150 }, speed: 20, confirmed: true })).failures[0].code, "out-of-range", "左臂超出範圍");
  same((await call("moveTo", { arm: "right", xyz: { x: 281, y: 0, z: 150 }, speed: 20, confirmed: true })).failures[0].code, "out-of-range", "右臂超出範圍");
  same((await worker.state()).arms.right.xyz, before, "被退回卻動了");
  const all = await Promise.all(Array.from({ length: 10 }, () => call("jog", { arm: "right", dir: "+Z", step: 5, speed: 20, confirmed: true })));
  same(all.filter((one) => one.ok).length, 1, "同時送十個");
  must(all.filter((one) => !one.ok).every((one) => one.failures[0].code === "busy"), "其他要說正在動");
  await worker.settle();
  const mid = (await worker.state()).arms.right.xyz;
  must(Math.abs(mid.z - before.z - 5) < 0.2, `走了 ${mid.z - before.z}`);
  // 畫面上：選方向、確認、連點五下
  await page.click(".pad-key", { text: "-Z" });
  await page.click(".tool-card .confirm");
  const spot = await page.run(() => { const box = document.querySelector(".tool-card button.main").getBoundingClientRect(); return [box.left + box.width / 2, box.top + box.height / 2]; });
  await page.mouse(...spot, 8);
  await sleep(300);
  await worker.settle();
  const after = (await worker.state()).arms.right.xyz;
  must(Math.abs(mid.z - after.z - 5) < 0.2, `畫面連點八下走了 ${mid.z - after.z}`);
  await shot("手動_連按");
});
await test("手臂斷線：說是哪一支，重新連線後回到原本那一關", async () => {
  await page.click(".tool-card header .icon-button", { text: "收起" });
  await go("時間");
  await call("sim.drop", { arm: "left" });
  await until(async () => (await worker.state()).arms.left.link === "lost", "後端發現斷線", 15);
  const now = await until((one) => one.main?.label.startsWith("確認"), "重新連線卡", 15);
  same(now.stage, "時間", "不能換關");
  await shot("手臂斷線");
  await sleep(4000);
  await worker.go(linked, { limit: 90 });
  same((await worker.look()).stage, "時間", "接著做");
});
await test("手臂報警：停在半路，要重新回原點；後端還活著", async () => {
  await call("sim.fault", { key: "move.right" });
  const got = await call("jog", { arm: "right", dir: "+Z", step: 20, speed: 20, confirmed: true });
  same(got.failures[0].code, "move-failed", "動作失敗");
  same((await call("jog", { arm: "right", dir: "+Z", step: 5, speed: 20, confirmed: true })).failures[0].code, "not-ready", "停在半路不能再動");
  await until((one) => one.main?.label === "再回原點", "請人清開、再回原點", 15);
  await shot("手臂停在半路");
  await worker.go(linked, { limit: 90 });
});
await test("結束逾時：說還沒停好，鏡頭不先關，停好才算結束", async () => {
  await go("展示網");
  await until((one) => one.main?.label === "開始運轉", "開始運轉", 10);
  await worker.go((one) => one.main?.label === "結束", { limit: 60 });
  await until(async () => (await worker.show()).items.some((one) => one.steps.length > 1 && one.result === null), "手臂正在做一件", 90);
  await call("sim.fault", { key: "line.end" });
  await page.click("button.main", { text: "結束" });
  const now = await until((one) => one.why.some((why) => why.includes("可能還在動")), "說可能還在動", 5);
  must(now.main.busy, "要顯示正在收尾");
  must((await worker.show()).running.vision, "鏡頭不能先關");
  await shot("結束逾時");
  await until(async () => (await worker.state()).dynamic === null, "真的結束", 60);
  await until((one) => !one.why.some((why) => why.includes("可能還在動")), "停好了就不再說可能還在動", 5);
  const truth = await worker.show();
  must(truth.run.endedAt && !truth.issues.length && truth.items.every((one) => !one.steps.length || one.result), "手上那件要做完");
});
await test("資料中斷：畫面停住說中斷，回來接著播；兩邊數字一樣", async () => {
  await go("展示網");
  await until((one) => one.main?.label === "開始運轉", "開始運轉", 10);
  await worker.go((one) => one.main?.label === "結束", { limit: 60 });
  const view = await chrome.page(`${base}/#show`);
  await sleep(30000);
  await call("sim.fault", { key: "show.cut" });
  await until((one) => one.why.some((why) => why.includes("資料中斷")), "工作台說中斷", 15);
  await sleep(2500);
  must((await view.run(() => document.querySelector(".showpage").className)).includes("cut"), "展示網要停住");
  await view.shot(`${out}/${String(20 + number++).padStart(2, "0")}_資料中斷_展示網.png`);
  await call("sim.fault", { key: "show.cut", on: false });
  await until((one) => !one.why.some((why) => why.includes("資料中斷")), "恢復", 15);
  // 運轉到一半一支手臂停住，另一支照做
  await call("sim.fault", { key: "line.arm.right" });
  await until((one) => one.why.some((why) => why.includes("右臂停住")), "說右臂停住", 90);
  await shot("運轉中一支手臂停住");
  const done = (await worker.show()).arms.left.done;
  await until(async () => (await worker.show()).arms.left.done > done, "左臂照做", 90);
  await page.click("button.main", { text: "結束" });
  await until(async () => (await worker.state()).dynamic === null, "結束", 70);
  await sleep(3500);
  const truth = await worker.show(), text = await view.run(() => document.querySelector(".showpage").innerText.replace(/\s+/g, " "));
  const total = truth.counts.ok + truth.counts.ng + truth.counts.unknown;
  must(text.includes(`${total}`) && [truth.counts.ok, truth.counts.ng, truth.arms.left.done, truth.arms.right.done].every((n) => text.includes(String(n))), `展示網對不上 ${JSON.stringify(truth.counts)} ${text}`);
  console.log("   後端", JSON.stringify([truth.counts, truth.arms, truth.boxes]), "\n   展示網", text.slice(0, 260));
  await view.shot(`${out}/${String(20 + number++).padStart(2, "0")}_展示網_異常結束.png`);
  await view.close();
  await worker.go(linked, { limit: 90 });
});
await test("運轉中後端被關掉：畫面說沒連上，重開後看得到「程式關掉了」", async () => {
  await go("展示網");
  await until((one) => one.main?.label === "開始運轉", "開始運轉", 15);
  await worker.go((one) => one.main?.label === "結束", { limit: 60 });
  await sleep(14000);
  await stop();
  await until((one) => one.main?.label !== "結束" && !one.main?.busy, "發現後端不見", 25);
  await shot("後端關掉");
  await start();
  await sleep(3000);
  const truth = await worker.show();
  same(truth.issues.at(-1)?.code, "closed", "要標程式關掉了");
  const { arms, claimed } = await worker.state();
  same([claimed, arms.left.link, arms.right.link], [false, "off", "off"], "重開後不自動連線");
  await until((one) => one.main?.label.startsWith("確認") || one.main?.label === "掃描鏡頭", "要重新連線", 20);
  await shot("後端重開_重新連線");
  await worker.go(linked, { limit: 90 });
  same((await worker.look()).stage, "展示網", "還在原本那一關");
});
await test("換到原本那組再切回：用的是那一組，檔案不變", async () => {
  await go("動態夾取");
  const file = () => readFileSync(`${data}/sim/groups/new-1/config.json`, "utf8"), before = file();
  const use = async (name) => { await page.click(".group-chip"); await page.click(".group", { text: name }); await page.click(".group-panel .soft", { text: "切到" }); await sleep(800); };
  await use("原本");
  same((await (await fetch(`${base}/api/v4/hello`)).json()).progress.group, "original", "後端的組");
  await shot("換到原本那組");
  await use("新的 1");
  same((await (await fetch(`${base}/api/v4/hello`)).json()).progress.group, "new-1", "後端的組");
  same(file(), before, "切換不能改設定檔");
});
await test("兩個頁面同時開：只有最後打開的能操作，重新整理就換回來", async () => {
  const old = (await worker.state()).page, covered = (one) => one.run(() => Boolean(document.querySelector(".write-card.moved")));
  const second = await chrome.page(`${base}/`);
  for (let i = 0; i < 50 && !(await covered(page)); i += 1) await sleep(200);
  must(await covered(page) && !(await covered(second)), "舊的那頁要蓋住、新的不用");
  await shot("工作台在別的頁面打開");
  const place = (await worker.state()).arms.right.xyz;
  const got = await (await fetch(`${base}/api/v4/do/jog`, { method: "POST", headers: { "content-type": "application/json", "x-v4": "1" }, body: JSON.stringify({ id: "old-page", page: old, args: { arm: "right", dir: "+Z", step: 5, speed: 20, confirmed: true } }) })).json();
  must(!got.ok, "舊頁面送的動作要退回");
  same((await worker.state()).arms.right.xyz, place, "舊頁面讓手臂動了");
  await page.click(".write-card.moved button.main", { text: "重新整理" });
  for (let i = 0; i < 50 && !(await covered(second)); i += 1) await sleep(200);
  must(await covered(second) && !(await covered(page)), "重新整理後要換回來");
  await second.close();
});
await test("還原設定：先列欄位；先不要就不變；按還原才換，原本那組不變", async () => {
  const read = (name) => readFileSync(`${data}/sim/groups/${name}`, "utf8"), before = read("new-1/config.json"), safe = [read("original/config.json"), read("original/cameras.json")];
  const open = async () => { await page.click(".group-chip"); await page.click(".group-panel .soft", { text: "還原設定" }); await until(() => page.run(() => Boolean(document.querySelector(".write-rows tbody tr"))), "列出欄位", 10); };
  await open();
  await shot("還原設定_列出欄位");
  await page.click(".write-card button", { text: "先不要" });
  await sleep(800);
  same(read("new-1/config.json"), before, "先不要，檔案卻變了");
  if (!(await page.run(() => Boolean(document.querySelector(".group-panel"))))) await open(); else { await page.click(".group-panel .soft", { text: "還原設定" }); await sleep(800); }
  await page.click(".write-card button.main", { text: "還原" });
  await sleep(1500);
  must(read("new-1/config.json") !== before, "按了還原，檔案沒變");
  same([read("original/config.json"), read("original/cameras.json")], safe, "原本那組被改了");
  await shot("還原後");
});
console.log("主控台錯誤", page.errors.slice(0, 8));
console.log(`${results.filter(([ok]) => ok).length}/${results.length} 過`);
chrome.close();
await stop();
process.exit(results.every(([ok]) => ok) ? 0 : 1);
