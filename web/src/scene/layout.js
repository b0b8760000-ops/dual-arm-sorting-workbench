// 3D 工作站的尺寸（mm）。座標：X 順著皮帶往下游；Y 往左臂；Z 皮帶面往上。
// 人看到、量到的 Y＝0 在右側鐵邊「內側」（使用者 2026-12-29 決定，和原本那組校正同一個起點）。
// 程式裡面的 Y 一律多 50（INNER）：內側是 50。只有顯示和輸入時才減掉、加上，算式和舊數據都不動。
//
// 數字來源（D 槽只讀）：
//   舊站 scene/coords.js 與 workcell.glb：底座、皮帶、鐵邊、收集盒。舊模型的 Y＝0 在綠帶邊，
//     所以這裡一律加上鐵邊寬（RAIL）。鐵邊寬 50、綠帶 300、全寬 400：2026-12-29 現場量的。
//   08_動態吸取/config.json：四道範圍、吸取線。設定檔寫「綠帶邊」，11/30 現場紀錄寫「鐵邊外緣」，
//     哪個對沒有紀錄；這裡先照設定檔換算，只用來畫圖，第 3 關會重新量。
//   overhead_measurement_calibrations.json：三台鏡頭看得到的範圍。
// 估計值：左臂位置（對稱）、鏡頭架與三台鏡頭的高度和角度（照實機照片與標點反推，沒有用尺量過）。
export const RAIL = 50;
/** 鐵邊內側在程式裡的 Y。和後端 geo.RAIL 一樣。 */
export const INNER = 50;
/** 程式裡的 Y ↔ 人看到的 Y（從鐵邊內側量）。 */
export const shownY = (y) => Math.round((y - INNER) * 10) / 10 + 0;

export const BELT = Object.freeze({ length: 1480, y0: RAIL, y1: RAIL + 300 });
export const RAILS = Object.freeze({ right: [0, RAIL], left: [BELT.y1, BELT.y1 + RAIL] });
/** 還沒量之前先填的尺寸：綠帶從、綠帶到、另一側鐵邊內側。綠帶離鐵邊內側約 12：從 2026-12-29 的現場照片用原本的校正算的。 */
export const EDGE = Object.freeze({ near: INNER + 12, far: INNER + 312, total: INNER + 324 });

export const ARMS = Object.freeze({
  right: Object.freeze({ x: 920, y: -119 + RAIL, yaw: 90, color: "#2f86e0", pickX: 840, estimated: false }),
  left: Object.freeze({ x: 920, y: 419 + RAIL, yaw: -90, color: "#7a6ff0", pickX: 993, estimated: true }),
});

const lane = (id, arm, from, to, color) => {
  const y0 = Math.max(BELT.y0, from + RAIL), y1 = Math.min(BELT.y1, to + RAIL);
  return Object.freeze({ id, arm, y0, y1, center: (y0 + y1) / 2, color });
};
export const LANES = Object.freeze([
  lane("L4", "right", 0, 67.5, "#5aa7ee"),
  lane("L3", "right", 67.5, 125.5, "#2f86e0"),
  lane("L2", "left", 187.5, 245, "#7a6ff0"),
  lane("L1", "left", 245, 310, "#a79ff7"),
]);
export const laneById = Object.fromEntries(LANES.map((row) => [row.id, row]));

/** 收集盒中心；每臂兩個，上游放立可帶、下游放橡皮擦。 */
export const BIN = Object.freeze({ size: 150, height: 60 });
export const BINS = Object.freeze([
  { arm: "right", product: "tape", x: 740, y: -139 + RAIL },
  { arm: "right", product: "eraser", x: 1100, y: -139 + RAIL },
  { arm: "left", product: "tape", x: 740, y: 439 + RAIL },
  { arm: "left", product: "eraser", x: 1100, y: 439 + RAIL },
]);
export const binFor = (arm, product) => BINS.find((bin) => bin.arm === arm && bin.product === product);

/** 鏡頭架只有一座：門型架跨過皮帶，三台都裝在上面（使用者 2026-12-25 指正）。橫樑往上游伸一支短臂吊主鏡頭，兩根立柱內側各夾一台。 */
export const RIG = Object.freeze({ x: 400, right: -22, left: 422, top: 390 });
/** 主鏡頭往下看 X 198～334；左右鏡頭在立柱旁往下游斜看 X 650～1200。 */
export const CAMERAS = Object.freeze({
  main: Object.freeze({ at: [266, 200, 370], look: [266, 200, 0], up: [-1, 0, 0], fov: 32.13, area: [198, 334, 50, 350] }),
  left: Object.freeze({ at: [380, 366, 274], look: [950, 212, 0], up: [0, 0, 1], fov: 55, area: [650, 1200, 80, 350] }),
  right: Object.freeze({ at: [393, 61, 262], look: [780, 171, 0], up: [0, 0, 1], fov: 55, area: [650, 1200, 50, 320] }),
});
export const EXIT_X = 334; // 主鏡頭最後看到的位置

/** 畫面要裝得下的範圍 [x0,x1,y0,y1,z0,z1]，yaw／pitch 是視角（度）。 */
export const VIEWS = Object.freeze({
  overview: { box: [0, 1480, -260, 610, 0, 280], yaw: -14, pitch: 34 },
  cameras: { box: [60, 1250, -130, 480, 0, 330], yaw: -24, pitch: 30 },
  arms: { box: [430, 1290, -260, 600, 0, 300], yaw: -12, pitch: 28 },
  manual: { box: [720, 1200, -60, 600, 0, 300], yaw: 28, pitch: 26 },
  "hand.right": { box: [760, 1080, -170, 290, 0, 330], yaw: -46, pitch: 30 },
  "hand.left": { box: [760, 1080, 90, 540, 0, 330], yaw: 26, pitch: 26 },
  lens: { box: [40, 1240, -60, 430, 0, 320], yaw: -20, pitch: 40 },
  teach: { box: [600, 1240, -260, 600, 0, 260], yaw: 18, pitch: 36 },
  vision: { box: [90, 760, -40, 420, 0, 320], yaw: -22, pitch: 36 },
  ruler: { box: [250, 640, -30, 400, 0, 60], yaw: -62, pitch: 44 },
  static: { box: [660, 1190, -190, 560, 0, 200], yaw: -12, pitch: 38 },
  pass: { box: [60, 560, -20, 400, 0, 200], yaw: -30, pitch: 40 },
  timing: { box: [120, 1240, -200, 520, 0, 280], yaw: -14, pitch: 34 },
});
