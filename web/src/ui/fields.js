// 設定檔的欄位名稱 → 人看得懂的說法。認不得的照原樣顯示。
import { stageOf } from "../flow/stages.js";

const WORDS = { right: "右臂", left: "左臂", main: "主鏡頭", L4: "第 4 道", L3: "第 3 道", L2: "第 2 道", L1: "第 1 道", eraser: "橡皮擦", "correction-tape": "立可帶" };
const LAST = {
  "belt.speed_mm_s": "帶速", "belt.speed_tolerance_ratio": "測速差太多就跳過", "timing.use_item_speed": "用鏡頭測速", "timing.item_speed_weight": "測速占多少", "timing.lead_time_s": "右臂提前量", "timing.left_lead_offset_s": "左臂比右臂多提前",
  pick_x_mm: "吸取點 X", world_x_slope: "換算（沿皮帶）", world_y_slope: "換算（橫向）", belt_z: "皮帶面高度", world_y: "中心 Y", x: "手臂 X", y: "手臂 Y", y_min_mm: "靠鐵邊的線", y_max_mm: "靠中間的線",
  product_threshold: "物品信心值", defect_conf_by_product: "瑕疵信心值",
  travel_speed_mm_min: "搬運速度（mm/分）", descend_speed_mm_min: "下降速度（mm/分）", hover: "等待高度", safe: "搬運高度", min_reach_radius_mm: "最小半徑", priority: "同時到的順序（0 先吸）",
  release: "放開高度", stage1_dry_verified: "空跑走過盒子", enabled: "啟用", model_path: "辨識模型", homography_file: "鏡頭換算檔", homography: "鏡頭換算", roi: "辨識範圍", index: "鏡頭編號", device_id: "鏡頭識別碼",
};
export function fieldName(path) {
  if (LAST[path]) return LAST[path];
  if (path.startsWith("stages.")) return `「${stageOf(path.slice(7))?.name || path.slice(7)}」量的結果`;
  const parts = path.split("."), end = LAST[parts.at(-1)];
  if (path.startsWith("cameras.")) return `${{ main: "主鏡頭", left: "左鏡頭", right: "右鏡頭" }[parts[1]]}換算`;
  if (path === "render.enabled") return "傳到網路";
  if (path.startsWith("vision.defect_conf_by_product.")) return `${WORDS[parts[2]] || parts[2]}瑕疵信心值`;
  return end ? [...parts.slice(0, -1).map((one) => WORDS[one] || (one === "ng_boxes" ? "盒子" : null)).filter(Boolean), end].join(" ") : path;
}
export function fieldValue(value, path) {
  if (path === "belt.speed_tolerance_ratio" && typeof value === "number") return value >= 1 ? "不跳過" : `差 ${Math.round(value * 100)}%`;
  if (value === null || value === undefined) return "－";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "number") return String(Math.round(value * 1000) / 1000);
  if (Array.isArray(value)) return value.map(fieldValue).join("、");
  return String(value).split(/[\\/]/).at(-1);
}
