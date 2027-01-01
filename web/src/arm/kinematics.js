// 六軸骨架的純算式（沒有畫面依賴）：角度 → 吸盤口位置，以及反過來。
// 只用來畫圖與假資料；接真手臂後，走位由控制器自己算，這裡不會變成送給手臂的指令。

/** 官方 URDF 六軸：原點（m）、固定旋轉、旋轉軸、角度限制（rad）。 */
export const JOINTS = [
  { xyz: [0, 0, 0.127], rpy: [0, 0, 0], axis: [0, 0, 1], lower: -1.919, upper: 2.792 },
  { xyz: [0.029687, 0, 0], rpy: [-1.5708, -1.5708, 0], axis: [0, 0, 1], lower: -0.61, upper: 1.221 },
  { xyz: [0.108, 0, 0], rpy: [0, 0, 0], axis: [0, 0, 1], lower: -2.094, upper: 1.047 },
  { xyz: [0.02, 0.16875, 0], rpy: [-1.5708, 0, 0], axis: [0, 0, 1], lower: -3.141, upper: 2.53 },
  { xyz: [0, 0, 0], rpy: [1.5708, -1.5708, 0], axis: [0, 0, 1], lower: -3.49, upper: 0.523 },
  { xyz: [0, 0, 0], rpy: [-1.5708, 0, 0], axis: [0, 0, -1], lower: -6.283, upper: 6.283 },
];
export const CUP = 0.05; // 3D 畫的吸盤長度（m）
let tool = CUP; // 算範圍用的長度：真的控制器報 X、Y、Z 時當成比較短，由後端告訴這裡
export const setTool = (length) => { if (length > 0) tool = length; };

const RAD = Math.PI / 180;
export const toRad = (list) => list.map((value) => value * RAD);
export const toDeg = (list) => list.map((value) => value / RAD);

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
const SHOULDER = { r: 0.029687, z: 0.127 }, UPPER = 0.108;
const FORE = Math.hypot(0.16875, 0.02), FORE_TILT = Math.atan2(0.02, 0.16875);

/**
 * 吸盤朝下、吸盤口在（方位角 th、半徑 r、高度 z；m）時的六軸角度（rad）。
 * 搆不到就伸到最遠，不會算出 NaN。
 */
export function solveDown({ th, r, z }, length = tool) {
  const dx = r - SHOULDER.r, dz = z + length - SHOULDER.z;
  const far = clamp(Math.hypot(dx, dz), Math.abs(FORE - UPPER) + 1e-4, FORE + UPPER - 1e-4);
  const line = Math.atan2(dz, dx);
  const inner = Math.acos(clamp((UPPER ** 2 + far ** 2 - FORE ** 2) / (2 * UPPER * far), -1, 1));
  const upper = line + inner; // 上臂與水平的夾角（手肘朝上）
  const ex = UPPER * Math.cos(upper), ez = UPPER * Math.sin(upper);
  const fore = Math.atan2(Math.sin(line) * far - ez, Math.cos(line) * far - ex);
  const j2 = Math.PI / 2 - upper;
  const j3 = FORE_TILT - fore - j2;
  return [th, j2, j3, 0, -(j2 + j3), 0].map((value, index) => clamp(value, JOINTS[index].lower, JOINTS[index].upper));
}

// ---- 3×3 矩陣（列優先）----
const times = (a, b) => [0, 1, 2].flatMap((i) => [0, 1, 2].map((j) => a[i * 3] * b[j] + a[i * 3 + 1] * b[3 + j] + a[i * 3 + 2] * b[6 + j]));
const apply = (m, [x, y, z]) => [m[0] * x + m[1] * y + m[2] * z, m[3] * x + m[4] * y + m[5] * z, m[6] * x + m[7] * y + m[8] * z];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const plus = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const minus = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
function euler([r, p, y]) { // Rz(y)·Ry(p)·Rx(r)
  const [cr, sr, cp, sp, cy, sy] = [Math.cos(r), Math.sin(r), Math.cos(p), Math.sin(p), Math.cos(y), Math.sin(y)];
  return [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr, sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr, -sp, cp * sr, cp * cr];
}
const spin = (sign, angle) => { const c = Math.cos(angle * sign), s = Math.sin(angle * sign); return [c, -s, 0, s, c, 0, 0, 0, 1]; };
const FIXED = JOINTS.map((joint) => euler(joint.rpy));

/** 六軸角度（rad）→ 吸盤口位置 p（m）、朝向 R，以及每一軸的位置與方向。 */
export function forward(angles) {
  let p = [0, 0, 0], R = [1, 0, 0, 0, 1, 0, 0, 0, 1];
  const axes = JOINTS.map((joint, index) => {
    p = plus(p, apply(R, joint.xyz));
    R = times(R, FIXED[index]);
    const row = { p, axis: apply(R, joint.axis) };
    R = times(R, spin(joint.axis[2], angles[index]));
    return row;
  });
  return { p: plus(p, apply(R, [0, 0, tool])), R, axes };
}

/** 手臂座標（mm）。 */
export function tipOf(degrees) {
  const [x, y, z] = forward(toRad(degrees)).p.map((value) => Math.round(value * 1e6) / 1e3);
  return { x, y, z };
}

export function solve(matrix, vector) {
  const rows = matrix.map((row, index) => [...row, vector[index]]), n = rows.length;
  for (let c = 0; c < n; c += 1) {
    let pivot = c;
    for (let r = c + 1; r < n; r += 1) if (Math.abs(rows[r][c]) > Math.abs(rows[pivot][c])) pivot = r;
    [rows[c], rows[pivot]] = [rows[pivot], rows[c]];
    for (let r = 0; r < n; r += 1) {
      if (r === c) continue;
      const k = rows[r][c] / rows[c][c];
      for (let i = c; i <= n; i += 1) rows[r][i] -= k * rows[c][i];
    }
  }
  return rows.map((row, index) => row[n] / row[index]);
}

/** 朝向不變，把吸盤口移到 p（m）。做不到回傳 null。 */
function reach(p, R, seed) {
  const W = 5; // 位置與角度的比重
  let q = [...seed];
  for (let i = 0; i < 80; i += 1) {
    const now = forward(q);
    const dp = minus(p, now.p);
    let dw = [0, 0, 0];
    for (let c = 0; c < 3; c += 1) dw = plus(dw, cross([now.R[c], now.R[c + 3], now.R[c + 6]], [R[c], R[c + 3], R[c + 6]]));
    dw = dw.map((value) => value / 2);
    if (Math.hypot(...dp) < 2e-6 && Math.hypot(...dw) < 1e-5) return q;
    const J = now.axes.map(({ p: at, axis }) => [...cross(axis, minus(now.p, at)).map((value) => value * W), ...axis]);
    const e = [...dp.map((value) => value * W), ...dw];
    const A = J.map((a, r) => J.map((b, c) => a.reduce((sum, value, k) => sum + value * b[k], 0) + (r === c ? 1e-6 : 0)));
    const step = solve(A, J.map((a) => a.reduce((sum, value, k) => sum + value * e[k], 0)));
    const big = Math.max(...step.map(Math.abs));
    q = q.map((value, index) => value + step[index] * Math.min(1, 0.35 / big));
  }
  return null;
}

/** 從現在的六軸角度（度）走到手臂座標 xyz（mm），朝向不變。搆不到回傳 null。 */
export function moveTip(degrees, { x, y, z }) {
  const seed = toRad(degrees), { p, R } = forward(seed), goal = [x / 1000, y / 1000, z / 1000];
  const parts = Math.max(1, Math.ceil(Math.hypot(...minus(goal, p)) / 0.03));
  let q = seed;
  for (let i = 1; i <= parts && q; i += 1) q = reach(p.map((value, k) => value + ((goal[k] - value) * i) / parts), R, q);
  return q && toDeg(q);
}
