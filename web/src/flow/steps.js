// 第 2～8 關各有哪些步驟。做完一步存一步；做到一半斷線或重開，只有那一步要重做。
// need：按下去之前要有什麼。cameras 三台鏡頭、arms 兩臂也要連好並回過原點。
import { DEFAULT_DIRECTIONS } from "../arm/rules.js";
import { ARM_IDS } from "../data/contract.js";

const step = (id, name, need = "arms") => Object.freeze({ id, name, need });
export const CHECK_PARTS = Object.freeze(["X", "Y", "Z", "suction", "home"]);

export const STEPS = Object.freeze({
  manual: ARM_IDS.flatMap((arm) => CHECK_PARTS.map((part) => step(`${arm}.${part}`, part))),
  camera: [step("edge", "鐵邊", "cameras"), step("lanes", "四道", "cameras"), step("main", "主鏡頭", "cameras"), step("left", "左鏡頭", "cameras"), step("right", "右鏡頭", "cameras")],
  arm: [step("right.points", "右臂對點"), step("right.check", "右臂核對"), step("right.height", "右臂高度"), step("right.place", "右臂盒子"), step("left.points", "左臂對點"), step("left.check", "左臂核對"), step("left.height", "左臂高度"), step("left.place", "左臂盒子")],
  static: [step("L4", "第 4 道"), step("L3", "第 3 道"), step("L2", "第 2 道"), step("L1", "第 1 道")],
  vision: [step("model", "選模型", "cameras"), step("try", "試看", "cameras"), step("good", "放好品", "cameras"), step("bad", "放瑕疵", "cameras")],
  timing: [step("belt", "皮帶", "cameras"), step("right", "右臂"), step("left", "左臂")],
  dynamic: [step("look", "只看"), step("right", "右臂早晚"), step("left", "左臂早晚"), step("box", "走到盒子"), step("live", "單件實吸"), step("mix", "混放")],
});

export const ARM_PARTS = Object.freeze(["points", "check", "height", "place"]);

/** 原本那組已經有的兩臂方向。 */
export const KNOWN_DIRECTIONS = Object.freeze({ right: DEFAULT_DIRECTIONS.right, left: DEFAULT_DIRECTIONS.left });
/** 原本那組已經有的時間：D 槽設定檔與動態紀錄裡的值。提前量不沿用，所以不列。 */
/** 原本那組的提前量（右 2.1、左 2.1＋0.5 秒）：和 2026-12-18 最後一次實吸用的設定檔相同，那次也是固定帶速 24.46。 */
export const KNOWN_LEAD = Object.freeze({ right: 2.1, left: 2.6 });
export const KNOWN_TIMING = Object.freeze({ belt: Object.freeze({ speed: 24.46, trials: [] }), arms: Object.freeze({ right: Object.freeze({ descend: 1.06, cycle: 11.2, trials: [] }), left: Object.freeze({ descend: 1.12, cycle: 17.4, trials: [] }) }) });
