// 假產線（純函式）：給一次運轉的設定和時間，就算出那一刻後端會回什麼。沒有計時器，所以不同視窗算出來一樣。
// 時間單位是「產線的秒」，速度與動作時間照真的數量級；rate 是播放倍速（真後端固定是 1）。
import { ARMS, EXIT_X, laneById } from "../scene/layout.js";

import { itemAt, STAGE, stepAt } from "../flow/show-view.js";

export const START_X = 110, SEE_X = 198;
const HALF = { tape: 56, eraser: 23 };
export const RECENT = 24; // 最近幾件給明細，其餘只留累計
/** 假現場的真相：帶速、每支手臂的動作時間（秒）。lag：下指令到真的開始動。 */
export const TRUTH = Object.freeze({
  belt: 24.9,
  right: Object.freeze({ align: 1.2, lag: 0.22, down: 1.1, hold: 0.3, carry: 3.9, drop: 1, back: 3.9 }),
  left: Object.freeze({ align: 1.2, lag: 0.38, down: 1.18, hold: 0.3, carry: 4.5, drop: 1, back: 4.5 }),
});
export const cycleOf = (arm) => { const m = TRUTH[arm]; return m.down + m.hold + m.carry + m.drop + m.back; };
export const wobble = (seed) => { let h = 7; for (const c of String(seed)) h = (h * 31 + c.charCodeAt(0)) % 9973; return ((h % 201) - 100) / 100; };

/** 混放、展示時的來料順序；同一支手臂兩件瑕疵隔得夠開。 */
const PATTERN = [["eraser", true, "L3"], ["tape", false, "L2"], ["tape", true, "L2"], ["eraser", false, "L4"], ["tape", true, "L4"], ["eraser", false, "L3"], ["eraser", true, "L1"], ["tape", false, "L1"]]
  .map(([product, bad, lane]) => ({ product, bad, lane }));
const EVERY = 7;
const GRAB = 12; // 偏超過這麼多 mm 就吸不到

/** 第 k 件放了什麼、幾秒放的；還沒放回傳 null。 */
function pieceAt(run, k) {
  if (!run.auto) return run.placed[k] || null;
  const born = 0.5 + k * EVERY;
  return run.endAt !== null && born >= run.endAt ? null : { ...PATTERN[k % PATTERN.length], born, quirk: run.quirks[k] };
}

/** 每一件從頭到尾會發生的事。cut：這之後手臂不再開始新的一件。 */
function build(run, until, cut) {
  const rows = [], free = { right: 0, left: 0 };
  let stop = null, busyTo = 0;
  for (let k = 0; ; k += 1) {
    const piece = pieceAt(run, k);
    if (!piece || piece.born > until) break;
    const { product, bad, lane, born, quirk } = piece, arm = laneById[lane].arm, m = TRUTH[arm], half = HALF[product], seed = `${run.id}.${k}`;
    const v = run.belt, read = run.sense === "bias" ? 1.1 : run.sense === "jitter" ? 1 + 0.15 * (Math.abs(wobble(`${seed}r`)) > 0.4 ? Math.sign(wobble(`${seed}r`)) : wobble(`${seed}s`)) : 1; // read：鏡頭測速不準，皮帶真的定速
    const seen = { t: born + (SEE_X + half - START_X) / v, x: SEE_X + half };
    const judgedAt = born + (EXIT_X + half - START_X) / v + 0.6;
    const verdict = quirk === "blur" ? "unknown" : bad ? "defect" : "good";
    const row = { id: k + 1, eid: `${run.id}-${k + 1}`, product, lane, arm: verdict === "defect" && run.mode !== "check" ? arm : null, y: laneById[lane].center + 3 * wobble(`${seed}y`),
      seen, judgedAt, verdict, speed: v * read * (1 + 0.003 * wobble(`${seed}v`)), image: null, steps: [], result: null, reason: null, resultAt: null,
      down: null, cycle: null, lateMs: null, offset: 1.2 * wobble(`${seed}o`), fake: { bad, held: quirk !== "slip", fell: null } };
    rows.push(row);
    if (!row.arm) continue;
    const miss = (reason, at) => Object.assign(row, { result: "missed", reason, resultAt: at });
    const pickX = ARMS[arm].pickX, fire = seen.t + (pickX - seen.x) / run.speed - run.lead[arm];

    if (fire >= cut) continue; // 已經按了結束，或手臂停了：還在等的就不吸
    if (quirk === "late" || free[arm] > fire - m.align) { miss("too_late", Math.max(judgedAt + 0.2, fire)); continue; }
    const touch = fire + m.lag + m.down, add = (name, t) => row.steps.push({ name, t });
    add(STAGE.plan, judgedAt + 0.05);
    add(STAGE.align, Math.max(judgedAt + 0.1, free[arm], fire - m.align - 0.4));
    add(STAGE.wait, fire - 0.35);
    add(STAGE.down, fire);
    row.down = m.lag + m.down; row.lateMs = 6 + 4 * wobble(`${seed}m`);
    row.fake.gap = v * (touch - (seen.t + (pickX - seen.x) / v)); // 吸盤碰到帶面時，物品已經過頭幾 mm（負的＝還沒到）
    if (Math.abs(row.fake.gap) > GRAB) row.fake.held = false;
    let end = touch + m.hold;
    if (run.toBox) {
      add(STAGE.carry, end); end += m.carry;
      add(STAGE.drop, end); end += m.drop;
      add(STAGE.back, end); end += m.back;
    } else { add(STAGE.back, end); end += 1.6; }
    if (quirk === "arm" && !stop) { // 手臂走到一半報錯：吸著的東西會掉
      const at = touch + m.hold + (run.toBox ? 1.2 : 0.2);
      stop = { arm, at }; row.steps = row.steps.filter((one) => one.t <= at); row.fake.fell = at; row.down = m.lag + m.down;
      free[arm] = Infinity; busyTo = Math.max(busyTo, at);
      continue;
    }
    Object.assign(row, { result: "done", resultAt: end, cycle: end - fire });
    free[arm] = end; busyTo = Math.max(busyTo, end);
  }
  return { rows, stop, busyTo };
}

/** 一次運轉的全部事情，以及它幾秒真的結束（按了結束要等手上那件做完）。 */
export function trace(run, until) {
  const limit = run.endAt ?? Infinity, dead = run.abortAt ?? Infinity;
  let all = build(run, until, limit);
  if (all.stop && all.stop.at < limit) all = { ...build(run, until, all.stop.at), stop: all.stop };
  const finish = dead < Infinity ? dead : run.endAt === null ? null : Math.max(run.endAt + 0.6, all.busyTo);
  return { ...all, finish };
}

export const lineTime = (run, now) => Math.max(0, ((now - run.start) / 1000) * run.rate);

/** 後端在 now（毫秒）會回的那一包，格式見 contract.js 的 Snapshot。 */
export function snapshot(run, now) {
  const clock = lineTime(run, now), { rows, stop, busyTo, finish } = trace(run, clock);
  const over = finish !== null && clock >= finish, t = over ? finish : clock;
  const counts = { ok: 0, ng: 0, unknown: 0 }, arms = { right: { done: 0, missed: 0 }, left: { done: 0, missed: 0 } }, boxes = { "right.tape": 0, "right.eraser": 0, "left.tape": 0, "left.eraser": 0 }, missed = {};
  const known = [];
  for (const row of rows) {
    const item = itemAt(row, t);
    if (!item) continue;
    if (over && item.verdict === "defect" && item.arm && !item.result) Object.assign(item, { result: "missed", reason: "stopped", resultAt: t }); // 還沒處理就結束：要有交代
    if (item.verdict) counts[{ good: "ok", defect: "ng", unknown: "unknown" }[item.verdict]] += 1;
    if (item.result) arms[item.arm][item.result] += 1;
    if (item.result === "missed") missed[item.reason] = (missed[item.reason] || 0) + 1;
    if (run.live && stepAt(item, STAGE.drop) !== null && stepAt(item, STAGE.back) !== null) boxes[`${item.arm}.${item.product}`] += 1;
    if (item.fake.fell !== null && item.fake.fell > t) item.fake = { ...item.fake, fell: null };
    known.push(item);
  }
  const issues = [];
  if (stop && stop.at <= t) issues.push({ id: `arm.${stop.arm}`, arm: stop.arm, code: "arm-stopped", t: stop.at });
  if (run.abortAt !== null && over) issues.push({ id: run.abortAs?.arm ? `arm.${run.abortAs.arm}` : "server", arm: run.abortAs?.arm || null, code: run.abortAs?.code || "closed", t: run.abortAt });
  const down = stop && t >= Math.max(stop.at, busyTo);
  return {
    run: { id: run.id, mode: run.mode, live: run.live, toBox: run.toBox, startedAt: run.start, endedAt: over ? run.start + (finish / run.rate) * 1000 : null, ending: run.endAt !== null && !over },
    t, rate: run.rate, counts, arms, boxes, missed, items: known.slice(-RECENT), issues,
    running: { vision: !over, arm: !over && !down && run.mode !== "check" }, quiet: 0,
    values: { belt: run.speed, lead: { ...run.lead }, arm: Object.fromEntries(["right", "left"].map((id) => [id, { travel: 80, down: 50, pickX: ARMS[id].pickX, hover: 60, safe: 120, release: 95 }])) },
  };
}

/** 幾毫秒後會結束（給「等它做完」用）。 */
export function msToFinish(run, now) {
  const { finish } = trace(run, lineTime(run, now) + 60);
  return finish === null ? null : Math.max(0, run.start + (finish / run.rate) * 1000 - now);
}

export const LEAD_RIGHT = Object.freeze({ right: 1.32, left: 1.56 }); // 剛好的提前量（帶速也準的時候）
/** 示範用：一直放料、實吸。 */
export const demoRun = (start, rate) => ({ id: "demo", mode: "show", start, rate, belt: TRUTH.belt, speed: TRUTH.belt, lead: { ...LEAD_RIGHT }, toBox: true, live: true, auto: true, placed: [], quirks: {}, endAt: null, abortAt: null });
