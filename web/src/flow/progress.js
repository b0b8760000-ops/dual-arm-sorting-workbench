// 八關的進度與校正分組（純函式）。畫面只讀這裡算出來的結果，存到哪裡由資料來源決定。
//
// 每一關：
//   status  todo 還沒通過／passed 通過／recheck 以前通過，但上游重做過或設備重開過，要重驗／skipped 使用者選擇略過（只有可略過的關）
//   errors  第 3、4 關最近一次核對差幾 mm：{ main: 0.3 }、{ right: 0.8 }；沒過的也記。重做時清掉
//   steps   做完存下來的步驟：{ 步驟: "done" | "trial" }。trial＝前面的關還沒過時試做的，不算數
//   data    這一關量到的東西（第 2 關兩臂方向、第 3 關鐵邊與四道與三台鏡頭、第 4 關兩臂、第 5 關每一次夾放、第 6 關模型與對答案、第 7 關帶速與兩臂時間、第 8 關左右臂提前量）
//   last    上一次通過的結果，「沿用上次」用它；重做失敗也不會弄丟。loaded: true＝從別組載入的
//   trusted  true＝載入後直接用、整關沒核對過
//   unchecked  第 3 關：載入後略過、沒核對的左右鏡頭。靜態夾取前要補核對
//
// 校正分組：第 1 關是「這次開機」的事，兩組共用；第 2～8 關屬於某一組。
//   stages 永遠是目前這一組；其他組收在 groups[].stages。
//   驗證過的組不會被改：在上面按「重做」或調運轉設定，會另開一組。
//   from：從哪一組複製來的；null＝從頭做，不沿用別組量過的。後端照這個決定哪些紀錄能拿來用。
//
// 載入測過的：把別組量過的放進這一組的 last，狀態一律 recheck，核對過才算通過。
//   原本那組的數字後端才有，所以只放標記 { source: "original" }，不複製數字。標記和自己量的可以混在一起。
import { canSkip } from "./quick.js";
import { KNOWN_LEAD } from "./steps.js";
import { directionsReady } from "../arm/rules.js";
import { ARM_IDS, CAMERA_IDS } from "../data/contract.js";
import { EDGE } from "../scene/layout.js";
import { STANDARD } from "./measure.js";
import { isOptional, SHOW_ID, STAGE_IDS, stageIndex, stageOf } from "./stages.js";
import { ARM_PARTS, KNOWN_DIRECTIONS, KNOWN_TIMING, STEPS } from "./steps.js";

export const PROGRESS_VERSION = 4;
export const GROUP_STAGES = Object.freeze(STAGE_IDS.slice(1));
const blank = () => ({ status: "todo", last: null, steps: {}, data: null });
const blankStages = () => Object.fromEntries(GROUP_STAGES.map((id) => [id, blank()]));

/** 原本那組：D 槽現在用的那套。每一關都可以「沿用上次」，但要先快速核對。第 8 關例外：提前量要重新量，不沿用。 */
function originalStages() {
  return Object.fromEntries(GROUP_STAGES.map((id) => [id, { ...blank(), status: "recheck",
    last: { result: "原本", at: null, data: { manual: { directions: KNOWN_DIRECTIONS }, timing: KNOWN_TIMING }[id] || null } }]));
}

export function emptyProgress() {
  return {
    version: PROGRESS_VERSION,
    current: STAGE_IDS[0],
    session: null, // 第 1 關是在哪一次開機通過的
    stages: { connect: blank(), ...blankStages() },
    group: "new-1",
    groups: [
      { id: "original", name: "原本", origin: "belt", verified: true, stages: originalStages() },
      { id: "new-1", name: "新的 1", origin: "rail", verified: false, from: null, stages: null },
    ],
  };
}

const STATUS = new Set(["todo", "passed", "recheck", "skipped"]);
/** 以前鐵邊是從外緣量的：換成從內側量的位置。只動畫面用的尺寸，校正的數字不動。 */
const INNER_GAP = EDGE.near - 50; // 舊的一律把綠帶邊當成 50
function innerEdge(data) {
  if (!isObject(data?.edge) || data.edge.zero === "inner") return data;
  const { near, far } = data.edge;
  return { ...data, edge: Number.isFinite(near) && Number.isFinite(far) ? { near: near + INNER_GAP, far: far + INNER_GAP, total: far + INNER_GAP + EDGE.total - EDGE.far, from: "rail", zero: "inner" } : { ...EDGE, from: "rail", zero: "inner" } };
}
const isObject = (value) => Boolean(value) && typeof value === "object" && !Array.isArray(value);

function restoreRow(row, id) {
  if (!isObject(row) || !STATUS.has(row.status)) return blank();
  const last = isObject(row.last) ? (id === "camera" ? { ...row.last, data: innerEdge(row.last.data) } : row.last) : null;
  const known = new Set((STEPS[id] || []).map((one) => one.id));
  const steps = Object.fromEntries(Object.entries(isObject(row.steps) ? row.steps : {}).filter(([key, value]) => known.has(key) && (value === "done" || value === "trial")));
  const errors = Object.fromEntries(Object.entries(isObject(row.errors) ? row.errors : {}).filter(([, value]) => Number.isFinite(value)));
  // 沒有結果紀錄就不算通過；不能略過的關不會是略過
  const status = row.status === "skipped" ? (isOptional(id) ? "skipped" : "todo") : last ? row.status : "todo";
  return { status, last, steps, data: isObject(row.data) ? (id === "camera" ? innerEdge(row.data) : row.data) : null, ...(Object.keys(errors).length ? { errors } : {}), ...(id === "camera" && uncheckedIn(row.unchecked).length ? { unchecked: uncheckedIn(row.unchecked) } : {}), ...(row.trusted === true && status === "passed" ? { trusted: true } : {}) };
}

/** 以前只是示意、沒有真的量過東西的關：當成沒做過。第 2 版是第 3～8 關，第 3 版是第 7、8 關。 */
const wasSketch = (version) => (version < 3 ? ["camera", "arm", "static", "vision", "timing", "dynamic"] : ["timing", "dynamic"]);
const dropSketch = (stages, version, original) => { const fresh = original && originalStages(); return { ...stages, ...Object.fromEntries((original ? ["timing", "dynamic"] : wasSketch(version)).map((id) => [id, fresh ? fresh[id] : blank()])) }; };

/** 讀回存檔；格式不對的部分當成沒做過，不猜。第 1 批的存檔（version 1）算成「新的 1」。 */
export function restoreProgress(saved) {
  const base = emptyProgress();
  if (!saved || ![1, 2, 3, PROGRESS_VERSION].includes(saved.version)) return base;
  const old = saved.version !== PROGRESS_VERSION;
  for (const id of STAGE_IDS) base.stages[id] = restoreRow(saved.stages?.[id], id);
  if (STAGE_IDS.includes(saved.current) || saved.current === SHOW_ID) base.current = saved.current;
  base.session = typeof saved.session === "string" ? saved.session : null;
  if (Array.isArray(saved.groups) && saved.groups.some((one) => one?.id === saved.group) && saved.groups.some((one) => one?.id === "original")) {
    base.group = saved.group;
    base.groups = saved.groups.filter((one) => typeof one?.id === "string").map((one) => ({
      id: one.id, name: String(one.name || one.id), origin: one.origin === "belt" ? "belt" : "rail", verified: one.verified === true, ...("from" in one ? { from: typeof one.from === "string" ? one.from : null } : {}),
      stages: one.id === saved.group ? null : Object.fromEntries(GROUP_STAGES.map((id) => [id, restoreRow(one.stages?.[id], id)])),
    }));
  }
  if (old) {
    base.stages = dropSketch(base.stages, saved.version, base.group === "original");
    base.groups = base.groups.map((one) => ({ ...one, verified: one.id === "original", stages: one.stages && dropSketch(one.stages, saved.version, one.id === "original") }));
  }
  return base;
}

/** 沒核對就先用的鏡頭（載入的、人按了略過）：記在這一關上，數字本身不動。 */
const uncheckedIn = (list) => (Array.isArray(list) ? CAMERA_IDS.filter((one) => list.includes(one)) : []);
export const uncheckedCameras = (progress) => (progress.stages.camera.status === "passed" ? uncheckedIn(progress.stages.camera.unchecked) : []);
const withStage = (progress, id, patch) => {
  const row = { ...progress.stages[id], ...patch };
  if (!row.unchecked?.length) delete row.unchecked;
  if (!row.trusted || row.status !== "passed") delete row.trusted;
  return { ...progress, stages: { ...progress.stages, [id]: row } };
};

/** 受影響的關：以前通過的改成要重驗，做到一半的步驟不算數。 */
function markAffected(progress, id) {
  return stageOf(id).affects.reduce((next, other) => {
    const row = next.stages[other];
    return withStage(next, other, { status: row.status === "passed" ? "recheck" : row.status, steps: {}, data: row.status === "todo" ? null : row.data });
  }, progress);
}

export const activeGroup = (progress) => progress.groups.find((one) => one.id === progress.group);

/** 可以載入的關。靜態可以略過；動態的提前量要重新量。 */
export const LOAD_STAGES = Object.freeze(["manual", "camera", "arm", "vision", "timing"]);
/** 最多載入到哪：加上第 8 關的提前量，就能直接到展示頁。 */
export const LOAD_UP_TO = Object.freeze([...LOAD_STAGES, "dynamic"]);
/** 一台一台、一支一支量的關：核對沒過時可以只重做那幾個。 */
export const PART_STAGES = Object.freeze({ camera: CAMERA_IDS, arm: ARM_IDS });
const ORIGINAL = Object.freeze({ source: "original" });
/** 從 from 那組現在可以載入哪幾關；已經通過的不動。 */
export function loadable(progress, from) {
  const now = activeGroup(progress), source = progress.groups.find((one) => one.id === from);
  if (!source?.stages || now.id === "original" || now.verified || from === now.id) return [];
  return LOAD_UP_TO.filter((id) => progress.stages[id].status !== "passed" && source.stages[id].last && (id !== "dynamic" || from === "original" || leadsOf(source.stages.dynamic.last.data)));
}
/** 載入到 to 這一關要換哪幾關；中間有一關兩邊都沒有，就到不了，回傳 null。 */
export function loadUpTo(progress, from, to) {
  const can = loadable(progress, from), span = LOAD_UP_TO.slice(0, LOAD_UP_TO.indexOf(to) + 1);
  return span.length && span.every((id) => can.includes(id) || progress.stages[id].status === "passed") ? span.filter((id) => can.includes(id)) : null;
}
/** 這一關自己還沒動過（只量了鐵邊不算，載入時會留著）。動過的預設不載入，免得把人量的蓋掉。 */
export const untouched = (progress, id) => { const row = progress.stages[id]; return row.status !== "passed" && !row.last && !Object.keys(row.steps).some((step) => step !== "edge"); };
const edgeOf = (row) => row?.data?.edge || row?.last?.data?.edge || null;
/** 現在有效的鐵邊：這一組的 → 別組最近量的 → 預設。後端也照這個順序找。 */
const edgeNow = (progress) => [progress.stages.camera, ...[...progress.groups].reverse().map((one) => one.stages?.camera)].map(edgeOf).find(Boolean) || { ...EDGE, from: "rail", zero: "inner" };
/** 沿用原本那組的鏡頭：把當下的鐵邊寫死在這一組，別組之後重量鐵邊才不會把它拉走。 */
function pinEdge(stages, edge) {
  const row = stages.camera;
  if (!row.last || edgeOf(row)) return stages;
  return { ...stages, camera: { ...row, last: { ...row.last, data: { ...(row.last.data || Object.fromEntries(CAMERA_IDS.map((one) => [one, { ...ORIGINAL }]))), edge } } } };
}
/** 載入後這一關的數字。沒有自己量過的（原本那組，或整關沿用它的）就放標記；鏡頭留著這一組量過的鐵邊。 */
function loadedData(progress, id, from, data) {
  if (id === "dynamic") return { lead: { ...(from === "original" ? KNOWN_LEAD : leadsOf(data)) }, ...(from !== "original" && sideOf(data) ? { side: { ...sideOf(data) } } : {}), ...(from !== "original" && extraOf(data) !== null ? { extra: data.extra } : {}) };
  const own = id === "camera" ? edgeOf(progress.stages.camera) : null; // 這一組剛量的鐵邊不能被蓋掉
  if (!PART_STAGES[id] || (data && from !== "original")) return data ? { ...data, ...(own ? { edge: own } : {}) } : null;
  return { ...(id === "camera" ? { edge: edgeNow(progress) } : {}), ...Object.fromEntries(PART_STAGES[id].map((one) => [one, { ...ORIGINAL }])) };
}
const groupPart = (stages) => Object.fromEntries(GROUP_STAGES.map((id) => [id, stages[id]]));
/** 把目前這組收好，改用 id 那組。 */
function swap(progress, id, groups = progress.groups) {
  const target = groups.find((one) => one.id === id);
  if (!target || id === progress.group) return progress;
  return { ...progress, group: id, stages: { connect: progress.stages.connect, ...target.stages },
    groups: groups.map((one) => (one.id === progress.group ? { ...one, stages: groupPart(progress.stages) } : one.id === id ? { ...one, stages: null } : one)) };
}
function openGroup(progress, stages, origin, from = null) {
  const number = 1 + Math.max(0, ...progress.groups.map((one) => Number(/^new-(\d+)$/.exec(one.id)?.[1]) || 0));
  const id = `new-${number}`;
  return swap(progress, id, [...progress.groups, { id, name: `新的 ${number}`, origin, verified: false, from, stages: from ? pinEdge(stages, edgeNow(progress)) : stages }]);
}

export function progressReducer(progress, action) {
  switch (action.type) {
    case "go":
      return STAGE_IDS.includes(action.id) || action.id === SHOW_ID ? { ...progress, current: action.id } : progress;

    // 做完一步就存。前面的關還沒過，只算試做
    case "step": {
      const row = progress.stages[action.id];
      if (!row || row.status === "passed" || !STEPS[action.id]?.some((one) => one.id === action.step)) return progress;
      const mark = canOperate(progress, action.id) ? "done" : "trial";
      const next = { steps: { ...row.steps, [action.step]: mark }, ...(action.data ? { data: { ...row.data, ...action.data } } : {}), ...(row.unchecked ? { unchecked: row.unchecked.filter((one) => one !== action.step) } : {}) }; // 重量過的就不算沒核對
      return withStage(progress, action.id, next);
    }

    // 還沒做完一步，但已經有要留的紀錄（第 5 關每夾一次）
    case "note": {
      const row = progress.stages[action.id];
      return !row || row.status === "passed" ? progress : withStage(progress, action.id, { data: { ...row.data, ...action.data } });
    }
    // 核對出來差幾 mm。過不過都記，最近一次的為準
    case "error":
      return withStage(progress, action.id, { errors: { ...progress.stages[action.id].errors, [action.key]: action.error } });

    // 可略過的關：不做也能往下走；之後想做再回來
    case "skip":
      return isOptional(action.id) && progress.stages[action.id].status !== "passed" ? withStage(progress, action.id, { status: "skipped" }) : progress;
    case "unskip": {
      const row = progress.stages[action.id];
      return row?.status === "skipped" ? withStage(progress, action.id, { status: row.last ? "recheck" : "todo" }) : progress;
    }

    // 認設備改了對應，每一組都受影響：換了鏡頭 → 鏡頭要重驗；換了序列埠 → 手動要整關重做（左右可能接反，不能只沿用）；後面跟著變黃
    case "wired": {
      if (!action.cameras && !action.ports) return progress;
      const rewire = (stages) => {
        let next = { stages };
        if (action.cameras) next = markAffected(withStage(next, "camera", { status: stages.camera.status === "passed" ? "recheck" : stages.camera.status, steps: {} }), "camera");
        if (action.ports) next = markAffected(withStage(next, "manual", blank()), "manual");
        return next.stages;
      };
      return { ...progress, stages: rewire(progress.stages), groups: progress.groups.map((one) => ({ ...one, verified: one.id === "original", stages: one.stages && rewire(one.stages) })) };
    }

    // 要改一組已經驗證過的：先複製一份成新的一組，原來的不動
    case "fork":
      return activeGroup(progress).verified ? openGroup(progress, groupPart(progress.stages), activeGroup(progress).origin, progress.group) : progress;

    // 改了運轉設定（帶速、手臂速度、高度、先吸哪一道）：動態要重新對準。帶速是人填的定速
    case "tuned": {
      let next = progress;
      if (Number.isFinite(action.belt)) {
        const row = next.stages.timing, put = (data) => (data ? { ...data, belt: { speed: action.belt, how: "typed", trials: [] } } : data);
        next = withStage(next, "timing", { data: put(row.data), last: row.last && { ...row.last, data: put(row.last.data) } });
      }
      if (next.stages.dynamic.status === "passed") next = withStage(next, "dynamic", { trusted: true }); // 照樣能跑，只標沒核對過
      return { ...next, groups: next.groups.map((one) => (one.id === next.group && one.id !== "original" ? { ...one, verified: false } : one)) };
    }

    // 右側「調整」：人看著吸，直接改提前量或換模型。照樣能跑，標沒核對過
    case "lead": {
      if (activeGroup(progress).verified || !leadsOf(action)) return progress;
      const row = progress.stages.dynamic, next = { lead: { right: action.lead.right, left: action.lead.left }, ...(sideOf(action) ? { side: { right: action.side.right, left: action.side.left } } : {}), ...(extraOf(action) === null ? {} : { extra: action.extra }) };
      return withStage(progress, "dynamic", { data: { ...row.data, ...next }, last: row.last && { ...row.last, data: { ...row.last.data, ...next } }, trusted: row.status === "passed" });
    }
    case "model": {
      if (activeGroup(progress).verified) return progress;
      const row = progress.stages.vision;
      return withStage(progress, "vision", { data: { ...row.data, model: action.model }, last: row.last && { ...row.last, data: { ...row.last.data, model: action.model } }, trusted: row.status === "passed" });
    }

    // 還原成上一份設定：那時候的量測結果一起回來，動態要重驗
    case "restored": {
      if (!isObject(action.stages) || progress.group === "original") return progress;
      const stages = Object.fromEntries(GROUP_STAGES.map((id) => [id, restoreRow(action.stages[id], id)]));
      if (stages.dynamic.status === "passed") stages.dynamic = { ...stages.dynamic, status: "recheck", steps: {} };
      return { ...progress, stages: { connect: progress.stages.connect, ...stages }, groups: progress.groups.map((one) => (one.id === progress.group ? { ...one, verified: false } : one)) };
    }

    // 量出來不合格，前面某幾步要重來
    case "undo": {
      const row = progress.stages[action.id];
      if (!row || row.status === "passed") return progress;
      const gone = new Set(action.steps.filter((step) => step.endsWith(".check")).map((step) => step.split(".")[0])); // 對點重來，舊的核對誤差不算了
      const left = (rows, keep) => (rows ? Object.fromEntries(Object.entries(rows).flatMap(([key, value]) => (gone.has(key) ? keep(key, value) : [[key, value]]))) : rows);
      return withStage(progress, action.id, { errors: left(row.errors, () => []), data: left(row.data, (key, { checks, ...rest }) => [[key, rest]]), steps: Object.fromEntries(Object.entries(row.steps).filter(([key]) => !action.steps.includes(key))) });
    }

    // 通過：mode = "new" 重新做的；"reuse" 沿用上次、只做了快速核對
    case "pass": {
      const stage = progress.stages[action.id];
      if (!stage || !canOperate(progress, action.id)) return progress; // 前面沒過，不能標通過
      let next;
      if (action.mode === "reuse") {
        if (!stage.last) return progress;
        const unchecked = action.id === "camera" ? uncheckedIn(action.unchecked).filter((one) => canSkip(stage, one)) : [];
        next = withStage(progress, action.id, { status: "passed", steps: {}, data: stage.last.data ?? null, trusted: undefined, ...(action.id === "camera" ? { unchecked } : {}) });
      } else {
        next = withStage(progress, action.id, { status: "passed", steps: {}, trusted: undefined, last: { result: action.result || "", at: action.at, data: action.data ?? stage.data } , data: action.data ?? stage.data });
      }
      if (action.id === "connect") next = { ...next, session: action.session ?? null };
      // 第 2～8 關該做的全過：這一組就算驗證過，之後不再改它
      if (GROUP_STAGES.every((id) => cleared(next, id) && !next.stages[id].trusted)) {
        next = { ...next, groups: next.groups.map((one) => (one.id === next.group ? { ...one, verified: true } : one)) };
      }
      return next;
    }

    // 重做：這一關回到未通過，下游立刻變黃（不等重做完，避免中途拿舊結果來跑）。
    // 驗證過的組不改，複製一份成新的一組再重做。
    case "redo": {
      if (!progress.stages[action.id]) return progress;
      const base = action.id !== "connect" && !isOptional(action.id) && activeGroup(progress).verified // 可略過的關不影響校正，不必另開一組
        ? openGroup(progress, groupPart(progress.stages), action.id === "camera" ? "rail" : activeGroup(progress).origin, progress.group) : progress;
      return markAffected(withStage(base, action.id, { status: "todo", steps: {}, data: null, errors: undefined, unchecked: undefined }), action.id);
    }

    // 略過的鏡頭要補核對（靜態夾取前）：數字沒變，後面通過的不用重驗
    case "verify":
      return uncheckedCameras(progress).length ? withStage(progress, "camera", { status: "recheck", steps: {} }) : progress;

    // 載入別組測過的：只換還沒通過的關，每一關都要快速核對過才算通過
    case "load": {
      const ids = loadable(progress, action.from).filter((id) => (action.ids ? action.ids.includes(id) : id !== "dynamic")), source = progress.groups.find((one) => one.id === action.from);
      if (!ids.length) return progress;
      if (action.trust && loadUpTo(progress, action.from, ids.at(-1))?.length !== ids.length) return progress; // 直接用：前面不能有洞
      let next = ids.reduce((made, id) => {
        const { last } = source.stages[id];
        return withStage(made, id, { status: "recheck", steps: {}, data: null, errors: undefined, unchecked: undefined, last: { result: source.name, loaded: true, at: last.at ?? null, data: loadedData(progress, id, source.id, last.data) } });
      }, progress);
      // 沒載入、但在載入那幾關後面的：是照舊數字做的，要重驗
      for (const id of GROUP_STAGES.filter((one) => !ids.includes(one) && ids.some((made) => stageOf(made).affects.includes(one)))) {
        const row = next.stages[id];
        next = withStage(next, id, { status: row.status === "passed" ? "recheck" : row.status, steps: {}, data: row.status === "todo" ? null : row.data });
      }
      // 直接用：人說都沒動過，不核對就算通過，但一直標著沒核對
      if (action.trust) next = ids.reduce((made, id) => withStage(made, id, { status: "passed", data: made.stages[id].last.data, trusted: true, ...(id === "camera" ? { unchecked: [...CAMERA_IDS] } : {}) }), next);
      return { ...next, groups: next.groups.map((one) => (one.id === next.group && one.from === null ? { ...one, from: source.id } : one)) };
    }

    // 快速核對有沒過的：核對過的留著，只重做其他的。下游一樣變黃，驗證過的組一樣另開一組
    case "redo-part": {
      const parts = PART_STAGES[action.id], row = progress.stages[action.id], keep = parts?.filter((one) => action.keep?.includes(one));
      if (!keep || !row.last || row.status === "passed" || keep.length === parts.length) return progress;
      const base = activeGroup(progress).verified ? openGroup(progress, groupPart(progress.stages), action.id === "camera" ? "rail" : activeGroup(progress).origin, progress.group) : progress;
      const old = { ...(action.id === "camera" ? { edge: edgeNow(progress) } : {}), ...row.last.data }, own = action.id === "camera" ? ["edge", "lanes"].filter((one) => old[one]) : [];
      const lanes = action.id === "camera" && keep.some((one) => !old[one] || old[one].source) ? ["lanes"] : []; // 留著載入的鏡頭：四道也沿用原本那組的
      const data = Object.fromEntries([...own.map((one) => [one, old[one]]), ...keep.map((one) => [one, old[one] || { ...ORIGINAL }])]); // 沒有自己的數字＝沿用原本那組的
      const steps = Object.fromEntries([...own, ...lanes, ...keep.flatMap((one) => (action.id === "arm" ? ARM_PARTS.map((part) => `${one}.${part}`) : [one]))].map((step) => [step, "done"]));
      const errors = Object.fromEntries(Object.entries(row.errors || {}).filter(([key]) => keep.includes(key)));
      return markAffected(withStage({ ...base, stages: pinEdge(base.stages, edgeNow(progress)) }, action.id, { status: "todo", steps, data: Object.keys(data).length ? data : null, errors: Object.keys(errors).length ? errors : undefined, ...(action.id === "camera" ? { unchecked: uncheckedIn(action.unchecked).filter((one) => keep.includes(one) && canSkip(row, one)) } : {}) }), action.id);
    }

    // 換了一次開機（重開後端、隔天、重新掃描）：第 1 關要重做，其餘照舊
    case "session":
      if (progress.stages.connect.status === "passed" && progress.session !== action.session) {
        return withStage(progress, "connect", { status: "recheck" });
      }
      return progress;

    // 同一次開機裡斷線、停在半路、重新掃描
    case "disconnect":
      return progress.stages.connect.status === "passed" ? withStage(progress, "connect", { status: "recheck" }) : progress;

    // 從頭做一組新的，原來的留著
    case "new-group":
      return openGroup(progress, blankStages(), "rail");
    // 換組：校正照那一組的，但動態一律要重驗
    case "use-group": {
      const next = swap(progress, action.id);
      return next !== progress && next.stages.dynamic.status === "passed" ? withStage(next, "dynamic", { status: "recheck", steps: {} }) : next;
    }

    case "reset":
      return emptyProgress();
    default:
      return progress;
  }
}

/** 這一關擋不擋後面：通過了，或本來就可以略過。 */
export const cleared = (progress, id) => isOptional(id) || progress.stages[id].status === "passed";
/** 前面該做的每一關都通過，這一關才能標「通過」。動作本身不看這個（動態例外）。 */
export function canOperate(progress, id) {
  const index = stageIndex(id);
  return index >= 0 && STAGE_IDS.slice(0, index).every((other) => cleared(progress, other));
}
/** 前面該做還沒過的關。動態空跑與實吸要全部過才能啟動。 */
export const missingBefore = (progress, id) => STAGE_IDS.slice(0, stageIndex(id)).filter((other) => !cleared(progress, other));
/** 每一關都看得到的誤差：三台鏡頭、兩支手臂。還沒量是 null。舊存檔沒有記的，從量到的結果裡找。 */
export function errorsOf(progress) {
  const worst = (checks) => (checks?.length ? Math.max(...checks.map((one) => one.error)) : null);
  const skipped = uncheckedCameras(progress), of = (id, key) => { const row = progress.stages[id]; return id === "camera" && skipped.includes(key) ? null : id === "arm" && row.trusted ? null : row.errors?.[key] ?? worst((row.data || (row.status !== "todo" && row.last?.data) || {})[key]?.checks); };
  return [...CAMERA_IDS.map((id) => ({ id: `camera.${id}`, error: of("camera", id), limit: STANDARD.camera[id] })), ...ARM_IDS.map((id) => ({ id: `arm.${id}`, error: of("arm", id), limit: STANDARD.arm.check }))]
    // tone：沒過一定是紅的；過了但上游重做過、設備重開過，是黃的
    .map((one) => ({ ...one, tone: skipped.some((id) => one.id === `camera.${id}`) || (one.id.startsWith("arm.") && progress.stages.arm.trusted) ? "skip" : one.error === null ? "none" : one.error > one.limit ? "bad" : progress.stages[one.id.split(".")[0]].status === "recheck" ? "old" : "ok" }));
}

/** 每一步現在算不算做完：試做的，在前面都過了之後要重來。 */
export function stepMark(progress, id, step) {
  const mark = progress.stages[id].steps[step];
  return mark === "trial" && canOperate(progress, id) ? undefined : mark;
}
export const nextStep = (progress, id) => STEPS[id].find((one) => !stepMark(progress, id, one.id)) || null;
/** 所有步驟都真的做完（不是試做）。 */
export const stepsDone = (progress, id) => STEPS[id].every((one) => stepMark(progress, id, one.id) === "done");

/** 這支手臂目前這組的世界方向；還沒核對完回傳 null。 */
export function worldDirections(progress, arm) {
  const map = progress.stages.manual.data?.directions?.[arm];
  return directionsReady(map) ? map : null;
}
/** 座標直達：這支手臂的第 4 關要真的通過。 */
export function armReady(progress, arm) {
  const row = progress.stages.arm;
  if (row.status !== "todo") return row.status === "passed";
  return ["points", "check", "place"].every((part) => stepMark(progress, "arm", `${arm}.${part}`) === "done");
}

/** 上方圓圖示的樣子：ok 綠、recheck 黃、skipped 虛線、now 藍、idle 灰。now 另外由 current 決定。 */
export function iconState(progress, id) {
  const status = progress.stages[id]?.status;
  if (status === "passed") return "ok";
  if (status === "skipped") return "skipped";
  if (status === "recheck") return "recheck";
  return "idle";
}

/** 第一個該做還沒通過的關；全部通過回傳 null。 */
export const firstOpen = (progress) => STAGE_IDS.find((id) => !cleared(progress, id)) || null;
export const showUnlocked = (progress) => firstOpen(progress) === null;
/** 左右微調，mm；正的往 Y＋。沒調過是 null。 */
export const SIDE_MAX = 10;
export const sideOf = (data) => ([data?.side?.right, data?.side?.left].every((one) => Number.isFinite(one) && Math.abs(one) <= SIDE_MAX) ? data.side : null);
/** 右臂雙道：第 4 道在下游吸，再多提前幾秒。沒調過是 null。 */
export const EXTRA_MAX = 1;
export const extraOf = (data) => (Number.isFinite(data?.extra) && Math.abs(data.extra) <= EXTRA_MAX ? data.extra : null);
/** 第 8 關要有這一組自己量過的提前量才能沿用。 */
export const leadsOf = (data) => (data?.lead?.right > 0 && data.lead.left > 0 ? data.lead : null);
export const canReuse = (progress, id) => id !== "connect" && (id !== "dynamic" || Boolean(leadsOf(progress.stages.dynamic.last?.data))) && progress.stages[id].status !== "passed" && Boolean(progress.stages[id].last) && !Object.keys(progress.stages[id].steps).length;
