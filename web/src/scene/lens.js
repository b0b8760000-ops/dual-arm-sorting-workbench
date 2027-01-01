// 三台鏡頭看到的位置（純算式）：工作站座標（mm）→ 轉正後畫面上的點。和 3D 裡的假影像用同一組鏡頭設定。
// 左右鏡頭直著鎖，原始畫面橫躺；後端轉正後才送來，所以畫面是直的 720×1280。
import { CAMERAS } from "./layout.js";

export const TURNS = Object.freeze({ main: 0, left: 90, right: 270 }); // 原始畫面要順時針轉幾度才是正的
/** 轉正後的畫面大小。 */
export const frameOf = (id, turns = TURNS) => ((turns?.[id] ?? TURNS[id]) % 180 ? [720, 1280] : [1280, 720]);
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const unit = (a) => { const size = Math.hypot(...a); return a.map((value) => value / size); };

/** 在鏡頭後面回傳 null。 */
export function project(id, [x, y, z = 0]) {
  const { at, look, up, fov } = CAMERAS[id];
  const forward = unit(look.map((value, index) => value - at[index]));
  const right = unit(cross(forward, up)), top = cross(right, forward);
  const gap = [x - at[0], y - at[1], z - at[2]], depth = dot(gap, forward);
  if (depth <= 1) return null;
  const [width, height] = frameOf(id), focal = height / 2 / Math.tan((fov * Math.PI) / 360);
  return [width / 2 + (focal * dot(gap, right)) / depth, height / 2 - (focal * dot(gap, top)) / depth];
}
