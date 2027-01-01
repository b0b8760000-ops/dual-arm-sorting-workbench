// 手動移動的規則（純函式）：方向對應、範圍、世界座標換算。畫面與資料來源都用這一份，送出前檢查、送到時再檢查一次。
import { ARMS, BELT, LANES } from "../scene/layout.js";
import { moveTip, solveDown, tipOf, toDeg } from "./kinematics.js";

export const AXES = Object.freeze(["X", "Y", "Z"]);
export const JOINT_IDS = Object.freeze(["J1", "J2", "J3", "J4", "J5", "J6"]);
export const SPEED = Object.freeze({ min: 1, max: 50, start: 20 }); // mm/秒、°/秒。手動不必更快
export const MIN_REACH = 137; // 離底座太近縮不到（現有設定 min_reach_radius_mm），mm
export const STEP = Object.freeze({ min: 0.1, max: 20, start: 5 });

// 數字與現有後端相同：app.py 的 RIGHT_CARTESIAN_LIMITS、arms\left\operating_settings.json。
const joints = { J1: [-110, 160], J2: [-35, 70], J3: [-120, 60], J4: [-180, 145], J5: [-200, 30], J6: [-360, 360] };
export const LIMITS = Object.freeze({
  right: { x: [80, 280], y: [-190, 180], z: [30, 260], joints },
  left: { x: [80, 280], y: [-190, 180], z: [20, 260], joints },
});

/**
 * 校正用的範圍（第 4、5 關）。belt：對十字、量皮帶高度，要能低到皮帶面；bin：收集盒在手臂側面，X、Y 要另外放寬。
 * 3D 裡手臂底座和皮帶面同高，所以皮帶面的 Z 是 0；接真手臂後要換成現場量到的數字。
 */
export const ZONES = Object.freeze({
  belt: { x: [80, 280], y: [-190, 180], z: [-6, 260] },
  bin: { x: [-120, 280], y: [-260, 260], z: [60, 260] },
});
const boxOf = (arm, zone) => ZONES[zone] || LIMITS[arm];

/** 世界方向 → 手臂方向。現有設定；第 2 關會逐一核對。 */
export const DEFAULT_DIRECTIONS = Object.freeze({
  right: Object.freeze({ X: "-Y", Y: "+X", Z: "+Z" }),
  left: Object.freeze({ X: "+Y", Y: "-X", Z: "+Z" }),
});
export const flip = (dir) => (dir[0] === "+" ? "-" : "+") + dir[1];
export const directionsReady = (map) => Boolean(map?.X && map?.Y && map?.Z);
/** 世界方向（例 "-X"）要送給手臂的方向。 */
export const toRaw = (map, dir) => (dir[0] === "+" ? map[dir[1]] : flip(map[dir[1]]));

/**
 * 核對方向：送出手臂方向 raw，本來以為會往世界 +axis，實際看到往 seen。
 * 回傳新的對應、哪一軸因此確定了。看到的是另一軸時，這一軸還要再走一次。
 */
export function observe(map, axis, raw, seen) {
  const real = seen[0] === "+" ? raw : flip(raw);
  if (seen[1] === axis) return { map: { ...map, [axis]: real }, sure: axis };
  return { map: { ...map, [seen[1]]: real, [axis]: map[seen[1]] }, sure: seen[1] };
}

/** 手臂方向或世界方向在工作站裡的向量，畫箭頭用。 */
export function dirVector(arm, frame, dir) {
  const sign = dir[0] === "+" ? 1 : -1;
  if (dir[1] === "Z") return [0, 0, sign];
  if (frame === "world") return dir[1] === "X" ? [sign, 0, 0] : [0, sign, 0];
  const yaw = ((ARMS[arm].yaw + (dir[1] === "Y" ? 90 : 0)) * Math.PI) / 180;
  return [Math.round(Math.cos(yaw)) * sign, Math.round(Math.sin(yaw)) * sign, 0];
}

const bad = (code, extra) => ({ ok: false, code, ...extra });
function outside(name, value, [min, max], unit) {
  if (!Number.isFinite(value)) return bad("not-number", { name });
  if (value < min - 1e-6) return bad("out-of-range", { name, side: "min", limit: min, unit });
  if (value > max + 1e-6) return bad("out-of-range", { name, side: "max", limit: max, unit });
  return null;
}
export const badSpeed = (speed) => outside("速度", speed, [SPEED.min, SPEED.max], "");
/** 步距只收正的：往哪邊走由方向決定，填負的會反過來走。 */
export const badStep = (step, unit) => outside("步距", step, [STEP.min, STEP.max], unit);

function poseProblem(arm, pose) {
  for (const [index, id] of JOINT_IDS.entries()) {
    const problem = outside(id, pose[index], LIMITS[arm].joints[id], "°");
    if (problem) return problem;
  }
  return null;
}

/** 直線走到手臂座標：先看範圍，再看搆不搆得到。成功回傳 to（六軸角度）。 */
export function planTo(arm, from, xyz, zone) {
  for (const axis of ["x", "y", "z"]) {
    const problem = outside(axis.toUpperCase(), xyz[axis], boxOf(arm, zone)[axis], "mm");
    if (problem) return problem;
  }
  const to = moveTip(from, xyz);
  if (!to || poseProblem(arm, to)) return bad("unreachable");
  return { ok: true, to, xyz };
}

/** 沿手臂方向（例 "+X"）走一小步。左右臂都檢查。 */
export function planJog(arm, from, dir, step, zone) {
  const problem = badStep(step, "mm");
  if (problem) return problem;
  const at = tipOf(from), key = dir[1].toLowerCase();
  return planTo(arm, from, { ...at, [key]: at[key] + (dir[0] === "+" ? step : -step) }, zone);
}

/** 吸盤朝下直接到手臂座標（mm）：吸盤可以繞著底座轉，用來去遠一點的地方。 */
export function planDown(arm, { x, y, z }, zone) {
  for (const [axis, value] of Object.entries({ x, y, z })) {
    const problem = outside(axis.toUpperCase(), value, boxOf(arm, zone)[axis], "mm");
    if (problem) return problem;
  }
  if (Math.hypot(x, y) < MIN_REACH) return bad("too-close");
  const to = toDeg(solveDown({ th: Math.atan2(y, x), r: Math.hypot(x, y) / 1000, z: z / 1000 })), got = tipOf(to);
  if (poseProblem(arm, to) || Math.hypot(got.x - x, got.y - y, got.z - z) > 0.5) return bad("unreachable");
  return { ok: true, to, xyz: { x, y, z } };
}

/** 整組六軸。吸盤口太低也擋（現有後端只看角度，這是新加的）。 */
export function planPose(arm, pose) {
  const problem = poseProblem(arm, pose);
  if (problem) return problem;
  const xyz = tipOf(pose);
  if (xyz.z < LIMITS[arm].z[0]) return bad("out-of-range", { name: "Z", side: "min", limit: LIMITS[arm].z[0], unit: "mm" });
  return { ok: true, to: pose, xyz };
}

export function planJoint(arm, from, joint, step) {
  return badStep(Math.abs(step), "°") || planPose(arm, from.map((value, index) => (index === joint ? value + step : value)));
}

/** 沒有後端的校正時，用 3D 的位置換算。格式和後端給的一樣：matrix 是 2×3，lanes 是各道帶面在手臂座標的高度。 */
export function drawnFrame(arm) {
  const at = (x, y) => worldToRobot(arm, { x, y, z: 0 }), o = at(0, 0), a = at(1000, 0), b = at(0, 1000);
  return { own: true, matrix: ["x", "y"].map((k) => [(a[k] - o[k]) / 1000, (b[k] - o[k]) / 1000, o[k]]), lanes: LANES.filter((one) => one.arm === arm).map((one) => ({ id: one.id, y: one.center, z: 0 })) };
}
const beltOf = (frame, y) => frame.lanes.reduce((best, one) => (Math.abs(one.y - y) < Math.abs(best.y - y) ? one : best)).z;
/** 皮帶座標（Y 從鐵邊量、Z 是離皮帶多高）→ 手臂座標。後端走過去用的是同一份換算。 */
export function toArm(frame, { x, y, z }) {
  const [px, py] = frame.matrix.map(([a, b, c]) => a * x + b * y + c);
  return { x: px, y: py, z: z + beltOf(frame, y) };
}
export function toWorld(frame, { x, y, z }) {
  const [[a, b, tx], [c, d, ty]] = frame.matrix, det = a * d - b * c, u = x - tx, v = y - ty, wy = (a * v - c * u) / det;
  const round = (value) => Math.round(value * 10) / 10 + 0;
  return { x: round((d * u - b * v) / det), y: round(wy), z: round(z - beltOf(frame, wy)) };
}

/** 世界座標（mm）→ 手臂座標。假資料用 3D 的位置換算；之後換成第 4 關算出來的模型。origin：Y＝0 在哪條邊。 */
export function worldToRobot(arm, { x, y, z }, origin = "rail") {
  const base = ARMS[arm], yaw = (base.yaw * Math.PI) / 180;
  const dx = x - base.x, dy = y + (origin === "belt" ? BELT.y0 : 0) - base.y;
  const round = (value) => Math.round(value * 1000) / 1000 + 0;
  return { x: round(dx * Math.cos(yaw) + dy * Math.sin(yaw)), y: round(-dx * Math.sin(yaw) + dy * Math.cos(yaw)), z };
}
export function robotToWorld(arm, { x, y, z }, origin = "rail") {
  const base = ARMS[arm], yaw = (base.yaw * Math.PI) / 180;
  const round = (value) => Math.round(value * 10) / 10 + 0;
  return { x: round(base.x + x * Math.cos(yaw) - y * Math.sin(yaw)), y: round(base.y + x * Math.sin(yaw) + y * Math.cos(yaw) - (origin === "belt" ? BELT.y0 : 0)), z: round(z) };
}
