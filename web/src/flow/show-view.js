// 運轉資料 → 某一刻該看到的樣子（純函式）。工作台第 8 關、展示網、3D、假資料都用這一份。
// 規則：還沒發生的事一律不顯示；資料停在哪裡，畫面就停在哪裡，不往後猜。
import { ARM_IDS } from "../data/contract.js";

/** 手臂一件做的六步，名稱和手臂程式印出來的一樣。 */
export const STAGE = Object.freeze({ plan: "排定吸取", align: "對準物品", wait: "等待到達", down: "下降吸取", carry: "送往收集盒", drop: "放入收集盒", back: "回等待點", idle: "等待中" });
/** 四個圖示：拍到、判定、吸走、入盒。 */
export const LIGHTS = Object.freeze(["seen", "judged", "taken", "boxed"]);
export const POP_MS = 5000; // 跳出的卡留多久

export const stepAt = (item, name) => item.steps.find((one) => one.name === name)?.t ?? null;
/** 平常要幾秒：還不知道下一步何時到之前，3D 先照這個走。 */
export const USUAL = Object.freeze({ right: Object.freeze({ down: 1.3, carry: 3.9 }), left: Object.freeze({ down: 1.5, carry: 4.5 }) });
/** 吸盤碰到帶面的時間；還沒下降是 null。 */
export const touchOf = (item) => { const at = stepAt(item, STAGE.down); return at === null ? null : at + (item.down ?? USUAL[item.arm].down); };

/** 這一件在 t 秒時已經知道的事。還沒拍到就是 null。 */
export function itemAt(item, t) {
  if (item.seen.t > t) return null;
  const judged = item.judgedAt !== null && item.judgedAt <= t, over = item.resultAt !== null && item.resultAt <= t;
  const steps = item.steps.filter((one) => one.t <= t);
  return { ...item, steps,
    ...(judged ? {} : { judgedAt: null, verdict: null, speed: null, image: null }),
    ...(over ? {} : { resultAt: null, result: null, reason: null, cycle: null }),
    ...(steps.some((one) => one.name === STAGE.down) ? {} : { lateMs: null }) };
}

/** 一件走到第幾個圖示。良品只到「判定」，後面是放行。 */
export function lightsOf(item) {
  if (!item) return { on: -1, free: false, stopped: false };
  if (!item.verdict) return { on: 0, free: false, stopped: false };
  if (item.verdict !== "defect") return { on: 1, free: true, stopped: false };
  const on = stepAt(item, STAGE.back) !== null && stepAt(item, STAGE.drop) !== null ? 3 : stepAt(item, STAGE.carry) !== null ? 2 : 1;
  return { on, free: false, stopped: item.result === "missed" };
}
/** 最近一次有動靜的時間。 */
const lastMove = (item) => Math.max(item.seen.t, item.judgedAt ?? 0, ...item.steps.map((one) => one.t), item.resultAt ?? 0);

export const yieldOf = ({ ok, ng }) => (ok + ng > 0 ? (100 * ok) / (ok + ng) : null);

/**
 * snap：讀回來的那一包（contract.js 的 Snapshot）。t：畫面播到第幾秒，永遠不超過 snap.t。
 * 件數是後端從頭累計的，這裡只扣掉「畫面還沒播到」的最近幾件。
 */
export function viewAt(snap, t) {
  if (!snap?.run) return null;
  const { run, rate } = snap, span = (POP_MS / 1000) * rate;
  const counts = { ...snap.counts }, boxes = { ...snap.boxes }, missed = { ...snap.missed };
  const arms = Object.fromEntries(ARM_IDS.map((id) => [id, { done: snap.arms[id].done, missed: snap.arms[id].missed, state: STAGE.idle, item: null, active: false }]));
  const items = [];
  for (const full of snap.items) {
    const now = itemAt(full, t);
    if (full.judgedAt !== null && full.judgedAt > t) counts[{ good: "ok", defect: "ng", unknown: "unknown" }[full.verdict]] -= 1;
    if (full.resultAt !== null && full.resultAt > t) {
      if (arms[full.arm]) arms[full.arm][full.result] -= 1; // 不在任何一道上的，沒有手臂
      if (full.result === "missed") missed[full.reason] -= 1;
    }
    const boxed = stepAt(full, STAGE.drop) !== null ? stepAt(full, STAGE.back) : null;
    if (run.live && boxed !== null && boxed > t) boxes[`${full.arm}.${full.product}`] -= 1;
    if (now) items.push(now);
  }
  const issues = snap.issues.filter((one) => one.t <= t), over = run.endedAt !== null && t >= snap.t - 1e-6;
  for (const item of items) {
    const last = item.steps.at(-1);
    if (!last || !item.arm || item.resultAt !== null || over) continue;
    arms[item.arm] = { ...arms[item.arm], state: last.name, item: item.id, active: last.name !== STAGE.plan };
  }
  for (const { arm, code } of issues) if (arm) arms[arm] = { ...arms[arm], state: code === "arm-lost" ? "斷線" : "停住了", active: false, broken: true };
  const lanes = {};
  for (const item of items) if (item.verdict && item.lane) lanes[item.lane] = item;
  const focus = items.reduce((best, item) => (!best || lastMove(item) >= lastMove(best) ? item : best), null);
  const recent = (at) => at !== null && at <= t && t - at <= span;
  return {
    t, items, counts, boxes, missed, arms, lanes, issues, over,
    seconds: Math.max(0, Math.floor(t / rate)), total: counts.ok + counts.ng + counts.unknown, yield: yieldOf(counts),
    focus, lights: lightsOf(focus),
    proofs: items.filter((item) => item.verdict === "defect" && recent(item.judgedAt)).slice(-2).reverse(),
    skips: items.filter((item) => item.result === "missed" && recent(item.resultAt)).slice(-2).reverse(),
  };
}

/** 一件算不算對：良品放行、瑕疵由手臂做完。還沒走完是 null。人看到不對可以另外說。 */
export function outcome(item) {
  if (!item?.verdict) return null;
  if (item.verdict === "unknown") return "wrong";
  if (item.verdict === "good") return "right";
  return item.result === null ? null : item.result === "done" ? "right" : "wrong";
}
/** 混放要真的混過：好的、左右臂各吸過瑕疵、兩種物品。回傳還缺哪些。 */
export function lacksOf(row) {
  const has = { good: (one) => one.verdict === "good", right: (one) => one.verdict === "defect" && one.arm === "right", left: (one) => one.verdict === "defect" && one.arm === "left", tape: (one) => one.product === "tape", eraser: (one) => one.product === "eraser" };
  return Object.keys(has).filter((key) => !row.some(has[key]));
}
/** 從 after 之後連續對了幾件（到第一個還沒走完的為止）；錯一件就從頭算。滿 need 件但還沒混齊，就接著數。 */
export function streakOf(items, after, need) {
  let row = [], wrong = null;
  for (const item of items) {
    if (item.id <= after) continue;
    const kind = outcome(item);
    if (kind === null) break;
    if (kind === "wrong") { row = []; wrong = item; } else { row.push(item); }
    if (row.length >= need && !lacksOf(row).length) break;
  }
  return { row, wrong };
}
