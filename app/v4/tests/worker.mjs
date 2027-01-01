// 一個照畫面做事的人：看現在該做什麼，就按那一個。點十字、對準、量紙、答「早晚」都看後端的模擬現場。
import { frameOf, project } from "../../../web/src/scene/lens.js";
import { worldToRobot } from "../../../web/src/arm/rules.js";
import { CAMERA_CROSSES } from "../../../web/src/flow/targets.js";
import { sleep } from "./chrome.mjs";

const LINES = { a: 62, b: 117.5, c: 175.5, d: 237.5, e: 295, f: 350 };
const BELT = 24.9; // 模擬皮帶真的走多快；鏡頭測速另外會亂跳
const BINS = { "right.tape": [740, -89], "right.eraser": [1100, -89], "left.tape": [740, 489], "left.eraser": [1100, 489] };

export function createWorker(page, base, { log = console.log, shots = null, cards = false } = {}) {
  const state = async () => (await fetch(`${base}/api/v4/hello`)).json().then((got) => got.state);
  const show = async () => (await fetch(`${base}/api/v4/show`)).json();
  const look = () => page.run(() => {
    const seen = (css) => [...document.querySelectorAll(css)].filter((one) => one.getClientRects().length);
    const main = seen("button.main").at(-1);
    return {
      stage: document.querySelector(".path [aria-current=step]")?.dataset.name, main: main && { label: main.innerText.trim(), busy: main.getAttribute("aria-busy") === "true", wait: main.classList.contains("wait") },
      sides: seen(".side-button").map((one) => one.innerText.trim()), checks: seen("button.card.check[aria-pressed=false], button.confirm[aria-pressed=false]").length, write: seen(".write-card").length,
      why: seen(".why, .warn, .fail-row").map((one) => one.innerText.trim().replace(/\s+/g, " ")), minis: seen(".minis li.now").map((one) => one.title || one.innerText.trim()),
      cam: document.querySelector(".stage-hole.marking")?.getAttribute("aria-label") || null, spot: document.querySelector(".spots li.now b")?.innerText || null, count: document.querySelector(".stage .chip.off")?.innerText || "",
      ruler: seen(".ruler").length ? document.querySelector(".ruler .tip b")?.innerText || "滿" : null, step: document.querySelector(".panel-main strong")?.innerText || null,
      bead: document.querySelector(".beads li.now")?.innerText || null, where: document.querySelector(".panel-main .where")?.innerText || null, feel: document.querySelector(".feel")?.className.split(" ").at(-1) || null,
      arm: document.querySelector(".arm-pick [aria-pressed=true]")?.classList[0]?.slice(4) || null, bin: document.querySelector(".values .now small")?.innerText || null, result: document.querySelector(".results")?.innerText || "",
      aim: seen(".aim-pad").length > 0, adjust: seen(".adjust").length > 0, again: seen(".fail-row, .cards .card.arm-left").length > 0, chosen: seen(".model[aria-pressed=true]").length, models: seen(".model").length, toast: document.querySelector(".toast")?.innerText || "",
    };
  });

  /** 小步移到目標：每一下都等手臂停好。 */
  async function nudge(arm, want, sizes) {
    for (let i = 0; i < 40; i += 1) {
      const { xyz } = (await state()).arms[arm];
      const goal = worldToRobot(arm, { x: want[0], y: want[1], z: 0 });
      const gap = [goal.x - xyz.x, goal.y - xyz.y];
      const [dx, dy] = arm === "right" ? [-gap[1], gap[0]] : [gap[1], -gap[0]]; // 手臂座標 → 世界方向
      const [name, much] = Math.abs(dx) > Math.abs(dy) ? [dx > 0 ? "下游" : "上游", Math.abs(dx)] : [dy > 0 ? "往左臂" : "往右臂", Math.abs(dy)];
      const size = [...sizes].reverse().find((one) => much >= one * 0.6);
      if (!size) return;
      await page.click(".aim-pad .seg button", { text: null, index: sizes.indexOf(size) });
      await page.click(".aim-key", { text: name });
      await settle();
    }
  }
  const settle = async () => { await sleep(120); for (let i = 0; i < 200; i += 1) { const { arms } = await state(); if (!arms.right.moving && !arms.left.moving) break; await sleep(60); } await sleep(160); };

  async function act(now) {
    if (now.write) { if (shots) await shots("寫入前確認"); await page.click(".write-card button.main"); return "寫入設定"; }
    if (now.cam && now.spot) {
      const id = { 主: "main", 左: "left", 右: "right" }[now.cam[0]], set = CAMERA_CROSSES[id], one = [...set.fit, ...set.check].find((row) => row.id === now.spot), off = (await state()).paper[`camera.${id}.${one.id}`] || [0, 0];
      const [u, v] = project(id, [one.x + off[0], one.y + off[1], 0]);
      const box = await page.run(() => { const { left, top, width, height } = document.querySelector(".stage-hole").getBoundingClientRect(); return { left, top, width, height }; });
      const mess = () => (Math.random() - 0.5) * 8; // 人不會點得剛剛好
      const [wide, high] = frameOf(id);
      await page.mouse(box.left + ((u + mess()) / wide) * box.width, box.top + ((v + mess()) / high) * box.height);
      await sleep(350);
      return `點十字 ${id} ${one.id}`;
    }
    if (now.ruler && now.ruler !== "滿") {
      const key = Object.entries({ "第 4 道 靠近 0 的邊": "a", "第 4、3 道之間": "b", "第 3 道 遠離 0 的邊": "c", "第 2 道 靠近 0 的邊": "d", "第 2、1 道之間": "e", "第 1 道 遠離 0 的邊": "f" }).find(([name]) => name === now.ruler)[1];
      const box = await page.run(() => { const { left, top, width } = document.querySelector(".ruler svg").getBoundingClientRect(); return { left, top, width }; });
      await page.mouse(box.left + ((LINES[key] - 4) / 416) * box.width, box.top + (130 / 416) * box.width);
      await sleep(80);
      // 用右邊的格子把數字打準
      await page.run((value) => { const input = document.querySelector(".ruler .fine input"); Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, value); input.dispatchEvent(new Event("input", { bubbles: true })); }, LINES[key] - 50); // 畫面從鐵邊內側量
      await sleep(80);
      return `放線 ${now.ruler}`;
    }
    if (now.main?.busy) return null;
    if (now.checks) { await page.click("button.card.check[aria-pressed=false], button.confirm[aria-pressed=false]"); await sleep(100); return "確認"; }
    if (now.models && !now.chosen) { await page.click(".model", { text: "現在用的" }); return "選模型"; }
    if (now.aim && now.stage === "手臂") {
      if (now.feel) {
        for (let i = 0; i < 40; i += 1) {
          const { feel } = await look();
          if (feel === "snug") break;
          if (feel === "tight") { await page.click(".aim-pad .seg button", { index: 0 }); await page.click(".aim-key", { text: "升" }); } else await page.click(".aim-key", { text: "降" });
          await settle();
          if ((await look()).checks) await page.click("button.card.check[aria-pressed=false]");
        }
        return (await page.click("button.main"), "紙剛好卡住");
      }
      if (now.bin) { await nudge(now.arm, BINS[`${now.arm}.${now.bin.startsWith("橡皮擦") ? "eraser" : "tape"}`], [1, 5, 10]); await page.click("button.main"); return `在${now.bin}上方`; }
      const [, x, seenY] = now.where.match(/X\s*(-?[\d.]+)\s*Y\s*(-?[\d.]+)/).map(Number), y = seenY + 50, kind = /\d/.test(now.bead) ? "fit" : "check", off = (await state()).paper[`arm.${now.arm}.${kind}.${now.bead}`] || [0, 0];
      await nudge(now.arm, [x + off[0], y + off[1]], [0.5, 1, 5]);
      await page.click("button.main");
      return `對準 ${now.arm} ${now.bead}`;
    }
    if (now.main?.label === "剛好") {
      const { gap } = (await show()).items[0].fake;
      if (Math.abs(gap) <= 2.5) { await page.click("button.main"); return `剛好（${gap}）`; }
      await page.click(".side-button", { text: gap < 0 ? "太早" : "太晚" });
      await sleep(200);
      await page.run((value) => { const input = document.querySelector(".gap-row input"); Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, value); input.dispatchEvent(new Event("input", { bubbles: true })); }, Math.min(20, Math.round(Math.abs(gap))));
      await sleep(150);
      await page.click("button.main");
      return `${gap < 0 ? "太早" : "太晚"} ${gap}，改提前量`;
    }
    if (now.stage === "時間" && now.main?.label.startsWith("開始")) { // 碼表：看橡皮擦走過兩個記號，人按總會差一點
      const far = await page.run(() => Number(document.querySelector(".belt-watch input")?.value));
      if (far) {
        await page.click("button.main", { text: "開始" });
        const began = Date.now();
        await sleep((far / BELT) * 1000 + (Math.random() - 0.5) * 300);
        await page.click("button.main", { text: "到了" });
        await sleep(300);
        return `碼表 ${far} mm，${((Date.now() - began) / 1000).toFixed(1)} 秒`;
      }
    }
    if (now.main?.wait || now.main?.label === "結束") return null; // 看完會自己收尾，不搶著按結束
    if (cards && now.main) { // 只點卡片：有框線、現在該做的那一張
      const label = await page.run(() => { const one = [...document.querySelectorAll(".cards .card.arm-right.tap, .cards .card.arm-left.tap, .cards .card.tap.busy, .cards .panel.tap, .values .tap, .beads .tap.now")].find((each) => each.getClientRects().length); document.querySelector("[data-try]")?.removeAttribute("data-try"); one?.setAttribute("data-try", ""); return one ? one.getAttribute("aria-label") || one.innerText.replace(/\s+/g, " ") : null; });
      if (label) { await page.click("[data-try]"); return `點卡片 ${label}`; }
    }
    if (now.main) { const { label } = now.main; await page.click("button.main", { index: (await page.run(() => [...document.querySelectorAll("button.main")].filter((one) => one.getClientRects().length).length)) - 1 }); return label; }
    return null;
  }

  /** 一直做，直到 until(畫面) 成立。 */
  async function go(until, { limit = 900, stuck = 240, on = null } = {}) {
    const began = Date.now();
    let last = Date.now(), words = "", same = 0;
    for (;;) {
      const now = await look();
      if (await until(now)) return now;
      if (on && (await on(now))) { last = Date.now(); continue; }
      const did = await act(now);
      if (did) { if (did !== words) log(`${((Date.now() - began) / 1000).toFixed(0).padStart(4)}s ${now.stage}｜${did}${now.why.length ? `｜${now.why.join("／").slice(0, 90)}` : ""}`); same = did === words ? same + 1 : 0; words = did; last = Date.now(); if (same > 25) throw new Error(`一直重複：${did} ${JSON.stringify(now)}`); }
      if (Date.now() - last > stuck * 1000 || Date.now() - began > limit * 1000) throw new Error(`卡住：${JSON.stringify(now)}`);
      await sleep(did ? 260 : 200);
    }
  }
  return { state, show, look, act, go, settle };
}
