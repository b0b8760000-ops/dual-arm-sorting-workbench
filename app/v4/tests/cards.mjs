// 步驟卡片點了就做：第 1、2、4 關。沒確認不動、連點只動一次、右臂先回原點、能跳著做。
// 用法：node cards.mjs http://127.0.0.1:5185 截圖資料夾（後端要用全新的資料夾開）
import { openChrome, sleep } from "./chrome.mjs";
import { createWorker } from "./worker.mjs";

const [base = "http://127.0.0.1:5185", out = "."] = process.argv.slice(2);
const chrome = await openChrome(), page = await chrome.page(`${base}/`), worker = createWorker(page, base);
let bad = 0;
const must = (ok, name, more = "") => { if (!ok) bad += 1; console.log(`${ok ? "✔" : "✘"} ${name} ${ok ? "" : JSON.stringify(more)}`); };
const card = (name) => page.run((words) => { const one = [...document.querySelectorAll(".cards .card:not(.check)")].find((each) => each.innerText.includes(words)); return one && { tap: one.classList.contains("tap"), state: one.querySelector("small").innerText }; }, name);
const tap = async (name, taps = 1) => { await page.run((words) => { document.querySelector("[data-try]")?.removeAttribute("data-try"); [...document.querySelectorAll(".cards .card:not(.check)")].find((one) => one.querySelector("strong").innerText === words)?.setAttribute("data-try", ""); }, name); return page.click("[data-try]", { taps }); };
const idle = async () => { let calm = 0; await sleep(500); for (let i = 0; i < 300; i += 1) { const now = await worker.look(); calm = now.main?.busy ? 0 : calm + 1; if (calm > 2) return now; await sleep(100); } throw new Error("一直在忙"); };
const arms = async () => (await worker.state()).arms;
try {
  await page.click("button.main", { text: "開始" });
  await worker.go(async () => (await card("右臂"))?.state === "點一下連線", { limit: 60 });
  await page.shot(`${out}/1_點一下連線.png`);
  await tap("左臂"); await idle();
  must((await arms()).left.link === "on" && (await arms()).right.link === "off", "點左臂只連左臂", await arms());
  await tap("右臂"); await idle();
  must((await card("左臂")).state === "等右臂先回" && !(await card("左臂")).tap, "右臂沒回原點，左臂不能點", await card("左臂"));
  await page.shot(`${out}/1_右臂先回原點.png`);
  await tap("左臂"); await sleep(400);
  must((await arms()).left.home === "no", "點了左臂也不動");
  await tap("右臂"); await sleep(400);
  must((await arms()).right.home === "no", "掃描後沒重按「人員已離開」：點右臂不動");
  await page.click(".card.check", { text: "人員已離開" }); await sleep(300);
  await tap("右臂"); await idle();
  must((await arms()).right.home === "yes" && (await arms()).left.home === "no", "點右臂只有右臂回原點");
  await tap("左臂"); for (let i = 0; i < 60 && !(await worker.look()).result.includes("已連線"); i += 1) await sleep(300);
  must((await worker.look()).result.includes("已連線"), "點左臂回原點後自動核對、連線通過", await worker.look());

  await page.click("button.main", { text: "下一關" }); await sleep(600);
  await page.click("button.main", { text: "開始" }); await sleep(600);
  await page.shot(`${out}/2_手動卡片.png`);
  const before = (await arms()).right.xyz;
  await tap("上升"); await sleep(1200);
  must((await arms()).right.xyz.z === before.z, "沒確認人員離開：點上升不動", (await arms()).right.xyz);
  await page.click(".card.check"); await sleep(200);
  await tap("上升", 3); await idle();
  const after = (await arms()).right.xyz;
  must(Math.abs(after.z - before.z - 10) < 0.5, "跳著點上升、連點三下：只走一步 10 mm", { before, after });
  must((await card("下游")).tap === false, "方向還沒回答，其他卡不能點");
  await page.shot(`${out}/2_點了上升.png`);
  await page.click("button.main", { text: "和箭頭一樣" }); await sleep(400);
  must((await card("上升")).state === "對了", "上升記成做過了", await card("上升"));
  await tap("上升"); await idle();
  must(Math.abs((await arms()).right.xyz.z - after.z - 10) < 0.5, "做過的再點一次，再走一步");
  await page.click("button.main", { text: "和箭頭一樣" }); await sleep(400);
  await tap("吸盤"); await sleep(600);
  must((await arms()).right.suction !== "on", "沒確認吸盤旁沒人：點吸盤不開", (await arms()).right.suction);
  await page.click(".card.check"); await sleep(200);
  await tap("吸盤"); await idle();
  must((await arms()).right.suction === "on", "確認後點吸盤就開", (await arms()).right.suction);
  await page.click("button.main", { text: "吸住了" }); await sleep(300);
  await tap("吸盤"); await idle();
  must((await arms()).right.suction === "off", "再點吸盤就關", (await arms()).right.suction);
  await page.click("button.main", { text: "放開了" }); await sleep(400);
  if ((await worker.look()).checks) await page.click(".card.check");
  await tap("回原點"); await idle(); await sleep(400);
  must((await arms()).right.home === "yes" && (await card("回原點")).state === "對了", "點回原點就回去");

  await worker.go((now) => now.stage === "手臂" && now.main?.label.startsWith("到十字"), { limit: 400, on: async (now) => { if (/^(下一關|開始)/.test(now.main?.label || "")) { await page.click("button.main"); await sleep(600); return true; } return false; } });
  const bead = (id) => page.click(".beads li", { text: null, index: id - 1 });
  await bead(3); await sleep(1000);
  must((await worker.look()).step !== "吸盤對準十字中心", "第 4 關沒確認：點編號不動");
  await page.click(".card.check"); await sleep(200);
  await bead(3); await idle();
  must((await worker.look()).bead === "3" && (await worker.look()).step === "吸盤對準十字中心", "點 3 就到十字 3", await worker.look());
  await page.shot(`${out}/4_點編號.png`);
  await page.click("button.main", { text: "對準了" }); await idle();
  must((await worker.look()).bead === "1", "對完 3 回去做還沒做的 1", (await worker.look()).bead);
  const ok = await page.run(() => [...document.querySelectorAll(".beads li")].map((one) => one.className.split(" ")[0]).join());
  must(ok === "now,wait,ok,wait,wait", "只有 3 記成做過", ok);
} catch (error) { bad += 1; console.log("✘", error.stack); await page.shot(`${out}/卡住.png`).catch(() => {}); }
must(!page.errors.length, "主控台沒有錯誤", page.errors);
chrome.close();
console.log(bad ? `有 ${bad} 項不對` : "全過");
process.exit(bad ? 1 : 0);
