// 量測的算式與合格標準（純函式）。畫面、假資料、測試都用這一份；誤差是真的算出來的。
// 標準是規劃第 6 節的建議值，使用者還沒定案，要改只改 STANDARD。
import { solve } from "../arm/kinematics.js";
import { INNER } from "../scene/layout.js";

export const STANDARD = Object.freeze({
  camera: Object.freeze({ main: 1, left: 3, right: 3 }), // 核對點，mm
  arm: Object.freeze({ fit: 2, check: 3 }), // 參與計算的點、核對點，mm
  height: 4, // 同一支手臂兩道的皮帶高度最多差多少，mm
  lane: 40, // 一道至少多寬才放得下物品，mm
  picks: 1, // 靜態夾取（可略過）每種做幾次：四道 × 兩種，共 8 次
  timing: Object.freeze({ belt: 3, distance: 1000, trials: 5, spread: 0.03, arm: 0.1 }), // 帶速用碼表量幾趟、走幾 mm；手臂幾趟；帶速差多少比例算按錯、手臂下降離中位數幾秒
  streak: 10, // 混放要連續對幾件
});

const finite = (list) => list.every(Number.isFinite);
/** 最小平方：rows × 未知數 ≈ values。解不出來回傳 null。 */
function leastSquares(rows, values) {
  const n = rows[0].length;
  const A = Array.from({ length: n }, (_, i) => Array.from({ length: n }, (_, j) => rows.reduce((sum, row) => sum + row[i] * row[j], 0)));
  const b = Array.from({ length: n }, (_, i) => rows.reduce((sum, row, k) => sum + row[i] * values[k], 0));
  const out = solve(A, b);
  return finite(out) && Math.max(...out.map(Math.abs)) < 1e8 ? out : null;
}
/** 平移、縮放到 ±1 左右，算起來才穩。 */
function normal(list) {
  const mean = [0, 1].map((k) => list.reduce((sum, p) => sum + p[k], 0) / list.length);
  const size = list.reduce((sum, p) => sum + Math.hypot(p[0] - mean[0], p[1] - mean[1]), 0) / list.length || 1;
  return { mean, size, go: (p) => [(p[0] - mean[0]) / size, (p[1] - mean[1]) / size], back: (p) => [p[0] * size + mean[0], p[1] * size + mean[1]] };
}

// ---- 鏡頭：畫面上的點 → 皮帶上的 mm ----
/** points：[{ pixel: [u, v], world: [x, y] }]，至少 4 點。 */
export function fitCamera(points) {
  if (points.length < 4) return null;
  const from = normal(points.map((p) => p.pixel)), to = normal(points.map((p) => p.world));
  const rows = [], values = [];
  for (const { pixel, world } of points) {
    const [u, v] = from.go(pixel), [x, y] = to.go(world);
    rows.push([u, v, 1, 0, 0, 0, -x * u, -x * v], [0, 0, 0, u, v, 1, -y * u, -y * v]);
    values.push(x, y);
  }
  const h = leastSquares(rows, values);
  return h && { h, from: { mean: from.mean, size: from.size }, to: { mean: to.mean, size: to.size } };
}
export function pixelToWorld({ h, from, to }, [px, py]) {
  const u = (px - from.mean[0]) / from.size, v = (py - from.mean[1]) / from.size;
  const w = h[6] * u + h[7] * v + 1;
  return [((h[0] * u + h[1] * v + h[2]) / w) * to.size + to.mean[0], ((h[3] * u + h[4] * v + h[5]) / w) * to.size + to.mean[1]];
}
const gapOf = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const biggest = (rows) => rows.reduce((best, row) => (!best || row.error > best.error ? row : best), null);
const cameraErrors = (model, list) => list.map((p) => ({ id: p.id, error: gapOf(pixelToWorld(model, p.pixel), p.world) }));

/** 合格看核對點。沒過時找出最可能錯的那一點：拿掉它就會過，才怪它；否則怪核對點自己。
 * 怪到某一點時，points 的誤差改用「不含那一點」算，圖上才看得出是它歪了。 */
export function judgeCamera(camera, points, checks) {
  const limit = STANDARD.camera[camera], model = fitCamera(points);
  if (!model) return { pass: false, limit, model: null, points: [], checks: [], blame: null };
  const rows = { points: cameraErrors(model, points), checks: cameraErrors(model, checks) };
  const worst = biggest(rows.checks), pass = worst.error <= limit;
  let blame = null;
  if (!pass) {
    blame = { kind: "check", id: worst.id, error: worst.error };
    let least = limit;
    for (const one of points) {
      const without = fitCamera(points.filter((p) => p !== one));
      const left = without && biggest(cameraErrors(without, checks)).error;
      if (left !== null && left <= least) { least = left; blame = { kind: "point", id: one.id, error: gapOf(pixelToWorld(without, one.pixel), one.world) }; rows.points = cameraErrors(without, points); }
    }
  }
  return { pass, limit, model, ...rows, blame };
}

// ---- 手臂：皮帶上的 mm → 手臂座標 ----
/** points：[{ world: [x, y], arm: [x, y] }]，至少 3 點、不能排成一線。 */
export function fitArm(points) {
  if (points.length < 3) return null;
  const from = normal(points.map((p) => p.world));
  const rows = points.map((p) => [...from.go(p.world), 1]);
  const x = leastSquares(rows, points.map((p) => p.arm[0])), y = leastSquares(rows, points.map((p) => p.arm[1]));
  return x && y ? { x, y, from: { mean: from.mean, size: from.size } } : null;
}
export function worldToArm({ x, y, from }, world) {
  const u = (world[0] - from.mean[0]) / from.size, v = (world[1] - from.mean[1]) / from.size;
  return [x[0] * u + x[1] * v + x[2], y[0] * u + y[1] * v + y[2]];
}
const armErrors = (model, list) => list.map((p) => ({ id: p.id, error: gapOf(worldToArm(model, p.world), p.arm) }));

export function judgeArm(points) {
  const limit = STANDARD.arm.fit, model = fitArm(points);
  if (!model) return { pass: false, limit, model: null, points: [], blame: null };
  let rows = armErrors(model, points);
  const pass = biggest(rows).error <= limit;
  let blame = null;
  if (!pass) {
    let least = Infinity;
    for (const one of points) {
      const without = fitArm(points.filter((p) => p !== one));
      if (!without) continue;
      const left = biggest(armErrors(without, points.filter((p) => p !== one))).error;
      if (left < least) { least = left; blame = { kind: "point", id: one.id, error: gapOf(worldToArm(without, one.world), one.arm) }; rows = armErrors(without, points); }
    }
  }
  return { pass, limit, model, points: rows, blame };
}
/** checks：[{ id, error }]，error＝算出來的位置和實際對準的位置差多少。 */
export function judgeArmCheck(checks) {
  const limit = STANDARD.arm.check, worst = biggest(checks), pass = Boolean(worst) && worst.error <= limit;
  return { pass, limit, checks, blame: pass || !worst ? null : { kind: "check", ...worst } };
}

/** 兩道的皮帶高度：差太多表示其中一次量錯。heights：{ L3: z, L4: z } */
export function judgeHeights(heights) {
  const [a, b] = Object.values(heights), gap = Math.abs(a - b);
  return { pass: gap <= STANDARD.height, gap, limit: STANDARD.height };
}

// ---- 鐵邊與四道（程式裡的 Y：鐵邊內側是 INNER，mm）----
/** near、far：綠帶靠鐵邊那一側、另一側；total：另一側鐵邊的內側。 */
export function edgeProblem({ near, far, total }) {
  if (near === null || far === null || total === null) return null;
  if (near < INNER) return { code: "wrong-edge" };
  if (near > INNER + 30) return { code: "ruler-shift" };
  if (far - near < 200) return { code: "belt-narrow" };
  if (total < far) return { code: "total-short" };
  return null;
}
/** lines：由鐵邊往內 6 條。第 4 道、第 3 道共用一條，第 2 道、第 1 道共用一條。 */
export const LINE_IDS = Object.freeze(["a", "b", "c", "d", "e", "f"]);
const READING = 2; // 兩次讀尺本來就會差一點，2 mm 內不算超出綠帶
export const lanesOfLines = (l) => ({ L4: [l.a, l.b], L3: [l.b, l.c], L2: [l.d, l.e], L1: [l.e, l.f] });
export function laneProblem(lines, edge) {
  if (LINE_IDS.some((id) => lines[id] === null || lines[id] === undefined)) return null;
  const lanes = lanesOfLines(lines);
  for (const [lane, [y0, y1]] of Object.entries(lanes)) {
    if (y1 <= y0) return { code: "lane-order", lane };
    if (y0 < edge.near - READING || y1 > edge.far + READING) return { code: "lane-outside", lane };
    if (y1 - y0 < STANDARD.lane) return { code: "lane-narrow", lane, width: y1 - y0 };
  }
  return lines.d < lines.c ? { code: "lane-order", lane: "L2" } : null;
}

// ---- 靜態夾取的紀錄 ----
/** runs：{ "L4.tape": [{ sucked, placed, trial }] }。試做的，前面的關過了之後就不算。 */
export const goodRuns = (runs, key, counted) => (runs?.[key] || []).filter((run) => run.sucked && run.placed && (counted ? !run.trial : true)).length;

// ---- 辨識對答案 ----
/** 一組要連續都對。沒看清楚只重放那一件；判錯整組重來。 */
export function judgeVerdict(piece, verdict) {
  if (verdict === "unknown" || verdict === "lane") return "again"; // lane：看到了，但在別的道
  return (verdict === "defect") === piece.bad ? "right" : "wrong";
}

// ---- 時間 ----
export function median(values) {
  const list = [...values].sort((a, b) => a - b), half = list.length >> 1;
  return !list.length ? null : list.length % 2 ? list[half] : (list[half - 1] + list[half]) / 2;
}
/** 走了幾 mm、花幾秒 → 每秒幾 mm。 */
export const beltSpeed = (distance, seconds) => Math.round((distance / seconds) * 100) / 100;
/**
 * kind "arm"：每一趟離中位數都在範圍內才算穩；"belt"：人按碼表，輸送帶本來就定速，量滿就能存，只標出差最多的那一趟。
 * odd：只有一趟不合、拿掉它其他都合，就是那一趟的問題；否則是整個不穩。
 */
export function judgeTrials(values, kind) {
  const { belt, spread, arm } = STANDARD.timing, trials = kind === "belt" ? belt : STANDARD.timing.trials;
  const bandOf = (list) => { const mid = median(list), room = kind === "belt" ? mid * spread : arm; return { mid, low: mid - room, high: mid + room }; };
  const outside = (list, { low, high }) => list.flatMap((value, index) => (value < low - 1e-9 || value > high + 1e-9 ? [index] : []));
  if (!values.length) return { pass: false, enough: false, mid: null, low: null, high: null, out: [], odd: null };
  const band = bandOf(values), out = outside(values, band), enough = values.length >= trials;
  let odd = null;
  if (out.length === 1) { const rest = values.filter((_, index) => index !== out[0]); if (rest.length >= trials - 1 && !outside(rest, bandOf(rest)).length) odd = out[0]; }
  if (kind === "belt" && out.length > 1) odd = out.reduce((worst, index) => (Math.abs(values[index] - band.mid) > Math.abs(values[worst] - band.mid) ? index : worst));
  return { pass: enough && (kind === "belt" || !out.length), enough, ...band, out, odd };
}
/** 沿用上次：量一趟，和存的比。 */
export function judgeAgain(value, saved, kind) {
  const limit = kind === "belt" ? saved * STANDARD.timing.spread : STANDARD.timing.arm, gap = value - saved;
  return { pass: Math.abs(gap) <= limit + 1e-9, gap, limit };
}

/** 吸盤到帶面時，物品離吸盤幾 mm（正的＝已經過頭，太晚）→ 新的提前量。 */
export const nextLead = (lead, mm, speed) => Math.max(0, Math.round((lead + mm / speed) * 100) / 100);
/** 0.1 秒等於幾 mm。 */
export const tenth = (speed) => speed / 10;
