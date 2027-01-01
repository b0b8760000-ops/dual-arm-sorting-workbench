// 第 3～6 關要用到的現場擺放：十字貼哪裡、哪幾道、哪些物品。座標單位 mm，Y 是程式裡的（比人看到的多 INNER，見 layout.js）。
import { EDGE, LANES } from "../scene/layout.js";

const at = (id, x, y) => Object.freeze({ id, x, y });
/** 每台鏡頭 6 個拿來算、2 個留著核對。 */
export const CAMERA_CROSSES = Object.freeze({
  main: { fit: [at("1", 215, 85), at("2", 215, 200), at("3", 215, 335), at("4", 315, 335), at("5", 315, 200), at("6", 315, 85)], check: [at("A", 265, 130), at("B", 265, 270)] },
  left: { fit: [at("1", 760, 140), at("2", 760, 270), at("3", 960, 95), at("4", 960, 195), at("5", 1150, 95), at("6", 1150, 270)], check: [at("A", 860, 170), at("B", 1060, 140)] },
  right: { fit: [at("1", 760, 270), at("2", 760, 130), at("3", 960, 305), at("4", 960, 205), at("5", 1150, 305), at("6", 1150, 130)], check: [at("A", 860, 230), at("B", 1060, 260)] },
});
/** 每支手臂先對 5 個，最多 7 個；另外 2 個核對。 */
export const ARM_CROSSES = Object.freeze({
  right: { fit: [at("1", 850, 150), at("2", 780, 145), at("3", 960, 95), at("4", 1010, 150), at("5", 860, 85), at("6", 930, 160), at("7", 800, 110)], check: [at("A", 840, 115), at("B", 960, 145)] },
  left: { fit: [at("1", 980, 250), at("2", 1060, 255), at("3", 890, 255), at("4", 960, 320), at("5", 1050, 315), at("6", 920, 290), at("7", 1010, 280)], check: [at("A", 993, 300), at("B", 920, 260)] },
});
export const FIT_START = 5;
/** 綠帶的位置和預設不一樣時，十字跟著綠帶一起移（取整數，才好貼）。和後端 geo.crosses 一樣。 */
export function shiftCrosses(set, near) {
  const off = Math.floor((near ?? EDGE.near) - EDGE.near + 0.5), move = (list) => list.map((one) => ({ ...one, y: one.y + off }));
  return off ? { fit: move(set.fit), check: move(set.check) } : set;
}

export const LANE_IDS = Object.freeze(LANES.map((lane) => lane.id)); // L4、L3、L2、L1：從鐵邊往內
export const lanesOfArm = (arm) => LANES.filter((lane) => lane.arm === arm).map((lane) => lane.id).sort().reverse();
export const PRODUCTS = Object.freeze(["tape", "eraser"]);

/** 第 3 關量到的四道；還沒量、或載入的沒有帶，就用後端說的（frames），再沒有才用畫圖的尺寸。 */
export function lanesFrom(data, frames) {
  return LANES.map((lane) => {
    const own = data?.lanes?.[lane.id];
    if (own) return { ...lane, y0: own[0], y1: own[1], center: (own[0] + own[1]) / 2 };
    const y = frames?.[lane.arm]?.lanes?.find((one) => one.id === lane.id)?.y, off = Number.isFinite(y) ? y - lane.center : 0;
    return off ? { ...lane, y0: lane.y0 + off, y1: lane.y1 + off, center: y } : lane;
  });
}

/** 第 6 關：好品、瑕疵各 4 件，四道、兩種物品都有。答案事先知道。 */
const piece = (bad) => (lane, index) => Object.freeze({ id: `${bad ? "bad" : "good"}.${lane}`, lane, product: PRODUCTS[index % 2], bad });
export const TRIALS = Object.freeze({ good: LANE_IDS.map(piece(false)), bad: LANE_IDS.map(piece(true)) });
/** 第 8 關每一步要放的東西。同一支手臂的兩件要隔開，wait 是這一件比「現在」晚幾秒放。 */
const put = (lane, product, bad, wait = 0) => Object.freeze({ id: `${lane}.${product}.${bad ? "bad" : "good"}`, lane, product, bad, wait });
export const RUNS = Object.freeze({
  look: [put("L2", "eraser", false), put("L3", "tape", true, 6)],
  right: [put("L3", "eraser", true)],
  left: [put("L2", "eraser", true)],
  box: [["L4", "tape"], ["L2", "tape"], ["L3", "eraser"], ["L1", "eraser"], ["L4", "eraser"], ["L2", "eraser"], ["L3", "tape"], ["L1", "tape"]].map(([lane, product], index) => put(lane, product, true, index * 11)),
  live: [put("L3", "tape", true), put("L2", "tape", true), put("L4", "eraser", true), put("L1", "eraser", true), put("L3", "eraser", false), put("L2", "tape", false)],
});
export const QUICK_TRIALS = Object.freeze([TRIALS.good[2], TRIALS.bad[1]]);
