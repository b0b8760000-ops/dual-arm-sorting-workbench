// 手臂示意動作的小工具。姿勢一律用「手臂底座的極座標」{ th, r, z }（rad、m），
// 轉向收集盒時會沿著圓弧走，不會從底座中間穿過去。
import { ARMS, laneById } from "./layout.js";

export const HOME = Object.freeze({ th: 0, r: 0.029687 + 0.16875, z: 0.127 + 0.108 + 0.02 - 0.05 });
/** 還沒回原點時的停放姿勢（示意）。 */
export const REST = Object.freeze({ th: 0.75, r: 0.158, z: 0.105 });

/** 工作站座標（mm）→ 這支手臂的極座標。 */
export function armLocal(id, [x, y, z]) {
  const arm = ARMS[id];
  const dx = (x - arm.x) / 1000, dy = (y - arm.y) / 1000;
  const yaw = (arm.yaw * Math.PI) / 180;
  const lx = dx * Math.cos(yaw) + dy * Math.sin(yaw), ly = -dx * Math.sin(yaw) + dy * Math.cos(yaw);
  return { th: Math.atan2(ly, lx), r: Math.hypot(lx, ly), z: z / 1000 };
}

/** 極座標 → 工作站座標（mm）。 */
export function armWorld(id, { th, r, z }) {
  const arm = ARMS[id];
  const angle = th + (arm.yaw * Math.PI) / 180;
  return [arm.x + r * 1000 * Math.cos(angle), arm.y + r * 1000 * Math.sin(angle), z * 1000];
}

/** 動態沒事做時等在哪：自己內側那一道的上方。 */
export const waiting = (id) => armLocal(id, [ARMS[id].pickX, laneById[id === "right" ? "L3" : "L2"].center, 60]);

export const clamp01 = (t) => Math.min(1, Math.max(0, t));
export const ease = (t) => { const k = clamp01(t); return k * k * (3 - 2 * k); };
/** 從 a 到 b 秒之間由 0 到 1。 */
export const ramp = (t, a, b) => ease((t - a) / (b - a));
export const mix = (a, b, t) => a + (b - a) * t;
export const mixPose = (a, b, t) => ({ th: mix(a.th, b.th, t), r: mix(a.r, b.r, t), z: mix(a.z, b.z, t) });

/** keys：[[秒, 姿勢], …]，中間平滑接起來。 */
export function poseAt(keys, t) {
  let i = 0;
  while (i < keys.length - 1 && t >= keys[i + 1][0]) i += 1;
  const from = keys[i], to = keys[i + 1];
  return !to || t <= from[0] ? from[1] : mixPose(from[1], to[1], ramp(t, from[0], to[0]));
}
