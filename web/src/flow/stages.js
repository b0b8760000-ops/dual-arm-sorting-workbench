// 八關的定義（使用者 2026-12-24 定案的順序）。純資料，沒有畫面依賴。
// affects：重做這一關後，哪些關的結果不能再直接用（會變黃「要重驗」）。只列後面的關：前面的關變黃，這一關就永遠標不了通過。
// optional：可做可不做。沒做、略過、要重驗，都不擋後面的關，也不影響後面的結果。
// 第 1 關只管「這次開機連上了沒」，不影響校正結果，所以不會讓後面變黃。
export const STAGES = Object.freeze([
  { id: "connect", name: "連線", affects: [] },
  { id: "manual", name: "手動", affects: ["arm", "static", "dynamic"] },
  { id: "camera", name: "鏡頭", affects: ["arm", "static", "vision", "timing", "dynamic"] },
  { id: "arm", name: "手臂", affects: ["static", "timing", "dynamic"] },
  { id: "static", name: "靜態夾取", affects: [], optional: true },
  { id: "vision", name: "辨識", affects: ["dynamic"] },
  { id: "timing", name: "時間", affects: ["dynamic"] },
  { id: "dynamic", name: "動態夾取", affects: [] },
]);

export const STAGE_IDS = Object.freeze(STAGES.map((stage) => stage.id));
export const SHOW_ID = "show"; // 展示網，不是關卡
export const isOptional = (id) => Boolean(stageOf(id)?.optional);
export const stageIndex = (id) => STAGE_IDS.indexOf(id);
export const stageOf = (id) => STAGES[stageIndex(id)] || null;
