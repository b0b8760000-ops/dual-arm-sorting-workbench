// 畫面上的字集中在這裡。一張卡：一個名稱、一個狀態。
export const CHECKS = [
  { id: "program", name: "其他程式已關", hint: "沒有其他程式正在占用手臂" },
  { id: "camera", name: "鏡頭沒被占用", hint: "沒有其他程式正在使用鏡頭" },
  { id: "people", name: "人員已離開", hint: "手臂轉得到的範圍內沒有人，也沒有東西會撞到" },
  { id: "estop", name: "實體急停可用", hint: "機器上的急停鈕伸手就按得到，已試過" },
];
export const PEOPLE = CHECKS[2];
export const AIR = { id: "air", name: "吸盤旁沒人", hint: "吸盤附近沒有人和障礙物，東西可以安全吸放" };
/** 第 2 關試吸盤：手要拿著東西去貼，所以不是「沒人」，而是手放哪裡。 */
export const HOLD = { id: "hand", name: "手只拿物品邊緣", hint: "把物品貼住吸盤；手指不要伸到吸盤和物品中間。這一步手臂不會動" };
export const RULER = { id: "ruler", name: "尺頂住鐵邊", hint: "有勾：尺的 0 頂住右側鐵邊的內側（靠綠帶那一面）。沒勾：尺的 0 放在綠帶邊" };
export const HAND = { id: "hand", name: "手只拿紙邊", hint: "手指不要伸到吸盤正下方" };
export const STOPPED = { id: "stopped", name: "皮帶停了", hint: "輸送帶要人關，程式不知道它停了沒" };
export const TURNING = { id: "turning", name: "皮帶在轉", hint: "輸送帶要人開，程式不知道它轉了沒" };
export const LANE_NAMES = { L4: "第 4 道", L3: "第 3 道", L2: "第 2 道", L1: "第 1 道" };
export const PRODUCT_NAMES = { tape: "立可帶", eraser: "橡皮擦", defect: "瑕疵" };
/** Y＝0 在哪：每一組都從右側鐵邊內側量。 */
export const ORIGIN_WORD = "Y＝0 鐵邊內側";
export const DEVICE_NAMES = { "camera.main": "主鏡頭", "camera.left": "左鏡頭", "camera.right": "右鏡頭", "arm.left": "左臂", "arm.right": "右臂", server: "後端" };
export const ARM_NAMES = { left: "左臂", right: "右臂" };

/** 瑕疵沒被吸走的原因。名稱照手臂程式的代號。 */
export const MISSED = { too_late: "來不及", box_not_set: "盒子沒設定", pick_x_not_set: "吸取點沒設定", unknown_product: "不認得的產品", no_lane: "不在滑道上", stale: "跟丟了", stopped: "還沒處理就結束", unknown: "原因不明" };
/** 第 8 關的一件哪裡不對 → 要做什麼。 */
export const WRONG = { blur: "沒看清楚：擺直，再放一次", wrong: "判定不對：回第 6 關再看一次", too_late: "手臂來不及：兩件放開一點", stopped: "還沒處理就結束了：再放一次", missed: "沒吸到：看氣管和吸盤，再試一次", fell: "沒進盒：回第 4 關看盒子位置", seen: "你說這件不對：再走一次" };
export const VERDICTS = { good: "良品", defect: "瑕疵", unknown: "未判定" };

/** 每種失敗：狀態、要做什麼（圖示＋幾個字）、主按鈕。 */
export const FAILS = {
  "camera-missing": { state: "沒有畫面", fixes: [["cable", "插緊線"], ["port", "換插孔"]], retry: "再掃描" },
  "arm-unreachable": { state: "連不上", fixes: [["power", "開電源"], ["cable", "插緊線"]], retry: "再連線" },
  "arm-lost": { state: "斷線", fixes: [["power", "開電源"], ["cable", "插緊線"]], retry: "再連線" },
  "home-failed": { state: "停在半路", fixes: [["clear", "清開障礙"]], retry: "再回原點" },
};
export const BEATS = [["watch", "看"], ["do", "做"], ["measure", "量"], ["done", "過"]];

/** 方向。世界：順著輸送帶看；手臂：站在手臂後面看。 */
export const DIR_WORDS = {
  world: { "+X": "下游", "-X": "上游", "+Y": "往左臂", "-Y": "往右臂", "+Z": "上升", "-Z": "下降" },
  arm: { "+X": "前", "-X": "後", "+Y": "左", "-Y": "右", "+Z": "上", "-Z": "下" },
};
export const PART_NAMES = { X: "下游", Y: "往左臂", Z: "上升", suction: "吸盤", home: "回原點" };

/** 按了卻不能做的原因。範圍類會說出是哪一軸、到多少。 */
export function reason(problem, armName) {
  if (!problem) return "";
  const { code, name, side, limit, unit } = problem;
  if (code === "out-of-range") return `超出範圍：${/^[XYZ]$/.test(name) ? `手臂 ${name}` : name} ${side === "max" ? "最大" : "最小"} ${limit}${unit ? ` ${unit}` : ""}`;
  return {
    "not-number": `${name} 要填數字`,
    unreachable: "搆不到這個位置",
    touching: "再降會壓到皮帶",
    tilted: "吸盤歪了：開「手動」回原點，再試",
    "too-close": "離底座太近，縮不到",
    "no-eraser": "鏡頭沒看到橡皮擦：放在第 3 道，再量一次",
    "old-shot": "這張舊了：重拍一張",
    "no-cross": "看不到十字：開燈，把紙擺進畫面",
    "not-found": "鏡頭沒看到：擺進黃框，再找一次",
    "model-file": "不是模型檔：選 .pt 檔",
    "model-big": "檔案太大：最多 500 MB",
    "model-kind": "這不是找物品用的模型，換一個",
    "model-save": "存不進電腦：看看硬碟空間，再試一次",
    "model-broken": "模型打不開：再試一次，或換一個",
    "model-short": `這個模型不認得${(problem.missing || []).map((id) => PRODUCT_NAMES[id]).join("、")}，換一個`,
    "wrong-edge": "尺的 0 要頂住鐵邊內側，再讀一次",
    "ruler-shift": "離太遠了：尺的 0 要頂住鐵邊內側，不是外緣",
    "belt-narrow": "綠帶太窄，兩邊再讀一次",
    "total-short": "兩鐵邊間比綠帶還窄，再量一次",
    "lane-order": `${LANE_NAMES[problem.lane]}的線跑到隔壁了`,
    "lane-outside": `${LANE_NAMES[problem.lane]}超出綠帶`,
    "lane-narrow": `${LANE_NAMES[problem.lane]}只有 ${problem.width} mm，放不下物品`,
    "no-world": `先在第 2 關核對${armName}的方向`,
    "move-failed": "停在半路",
    busy: "手臂還在動，等它停下",
    dynamic: "動態運轉中",
    "not-ready": "還沒連好",
    "not-confirmed": "先按確認",
    "not-calibrated": "前面的關還沒過",
    "switch-failed": "模式沒換成，已經收尾，再開始一次",
    "pair-reach": "右臂伸不到雙道的位置，先用單件",
    mismatch: "校正數字和量到的不一樣：重做鏡頭或手臂那一關",
    "no-answer": "沒有回應，再按一次",
    "old-page": "這一頁舊了：重新整理",
    "no-history": "還沒有上一份",
    "read-only": "「原本」這組不能改",
    "config-confirm": "設定又變了：再看一次再按",
    "no-item": "沒等到東西：放上去，再看一次",
    "vision-failed": "辨識程式開不起來：重新掃描鏡頭，再試一次",
    "camera-missing": "鏡頭沒有畫面：重新掃描",
    "arm-lost": "手臂斷線：插緊線，再重新連線",
    "end-timeout": "手臂可能還在動，先不要靠近；有危險按實體急停",
    "not-moved": `${armName || "手臂"}沒有動：看電源，再按一次`,
    cancelled: "已經取消",
    "suction-on": "吸盤可能還開著：先開「手動」按「關」，再看現場",
    disk: "存不進硬碟：清出空間，再按一次",
    "start-cancelled": "已經取消啟動",
    "vision-silent": "鏡頭那邊沒消息：按結束，再重新掃描鏡頭",
  }[code] || "沒有成功，再試一次";
}
