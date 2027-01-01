// 接後端的資料來源，約定同 contract.js。所有判斷都在後端；這裡只負責送、收、斷線時說清楚。
import { setTool } from "../arm/kinematics.js";
import { ARM_IDS, CAMERA_IDS } from "./contract.js";
import { look } from "./look.js";

const API = "/api/v4", LOST = 4000;
const offlineArm = (arm) => ({ ...arm, link: "off", home: "no", moving: null });
const ACTIONS = ["claim:checks", "scanCameras", "connectArms:ids", "verifyConnection", "quickCheck:stage", "release", "viewCamera:camera", "jog", "jogJoint", "movePose", "moveTo", "suction",
  "freezeCamera", "refinePoint", "solveCamera", "checkCamera", "goWorld", "solveArm", "findItem", "pickOnce", "useModel", "judgeNext", "measureBelt", "timeBelt", "typeBelt", "timeArm", "endDynamic", "turnCamera", "getTune", "setTune", "setLead", "switchRun", "cameraWindow", "getConf", "setConf", "tryVision", "listDevices", "setDevices", "pointAt"];
const ALWAYS = new Set(["endDynamic", "release"]); // 停下來的指令：進度沒存好、頁面舊了也要送得出去

async function getJson(path, options) {
  const answer = await fetch(API + path, { cache: "no-store", ...options });
  if (!answer.ok) throw new Error(`${path} ${answer.status}`);
  return answer.json();
}
const post = (path, body, signal) => getJson(path, { method: "POST", signal, headers: { "content-type": "application/json", "x-v4": "1" }, body: JSON.stringify(body) });
const setLook = (mode) => { look.picture = mode === "real" ? "" : "模擬影像"; look.frames = (camera, turn, wide, lines) => `${API}/cameras/${camera}.jpg?n=${turn}${wide ? `&w=${wide}` : ""}${lines ? "&lines=1" : ""}`; look.found = (key, turn) => `${API}/found/${key}.jpg?n=${turn}`; };
const newId = () => [...crypto.getRandomValues(new Uint32Array(3))].map((one) => one.toString(36)).join("");

/** 展示網也要用的：讀運轉資料、模擬時塞狀況。 */
function simShow() {
  const press = (key, on = true) => post("/do/sim.fault", { id: newId(), args: { key, on } }).catch(console.error);
  let cut = false;
  return { inject: (key) => { press(key); return true; }, isBroken: () => cut, setBroken: (on) => { cut = on; press("show.cut", on); } };
}
const readShow = () => getJson("/show");

export async function createBackendShowSource() {
  const { mode } = await getJson("/hello");
  setLook(mode);
  return { fake: false, sim: mode === "sim", readShow, ...(mode === "sim" ? { test: simShow() } : {}) };
}

export async function createBackendSource() {
  const page = newId(); // 同時開兩個工作台時，只有最後打開的那一頁能下指令
  const hello = await getJson(`/hello?page=${page}`), sim = hello.mode === "sim";
  setLook(hello.mode); setTool(hello.tool);
  let unsaved = null; // 進度沒存成的原因；存好就清掉
  const mine = (next) => ({ ...next, unsaved, replaced: Boolean(next.page) && next.page !== page });
  let state = mine(hello.state), online = true, heard = Date.now(), gone = new AbortController();
  const listeners = new Set(), tell = () => listeners.forEach((fn) => fn());
  const set = (next) => { state = next; tell(); };

  // ---- 設備狀態：有變才回；後端不見了就全部當成沒連上，不留舊的「已連線」----
  function drop() {
    if (!online) return;
    online = false;
    gone.abort(); gone = new AbortController();
    set({ ...state, claimed: false, task: null, dynamic: null, watch: null, cameras: Object.fromEntries(CAMERA_IDS.map((id) => [id, { state: "idle" }])), arms: Object.fromEntries(ARM_IDS.map((id) => [id, offlineArm(state.arms[id])])) });
  }
  async function follow() {
    for (;;) {
      const stop = new AbortController(), late = setTimeout(() => stop.abort(), 16000);
      try {
        const next = await getJson(`/state?since=${online ? state.version : -1}`, { signal: stop.signal });
        const back = !online;
        online = true; heard = Date.now();
        if (next.version !== state.version || back || next.session !== state.session) set(mine(next));
        if (back) save();
      } catch {
        if (Date.now() - heard > LOST) drop();
        await new Promise((done) => setTimeout(done, 700));
      } finally { clearTimeout(late); }
    }
  }
  // 停在等狀態時後端被關掉，瀏覽器不一定馬上知道；所以另外輕輕問
  const beat = setInterval(async () => { if (unsaved && wanted !== null) save(); try { await getJson("/show", { signal: AbortSignal.timeout(3000) }); heard = Date.now(); } catch (error) { if (/503/.test(error.message)) heard = Date.now(); else if (Date.now() - heard > LOST) drop(); } }, 2000);

  // ---- 進度：照順序存；下指令前一定先存好，後端才知道是哪一組 ----
  let wanted = null, saving = Promise.resolve();
  function save() {
    saving = saving.then(async () => {
      if (wanted === null) return;
      const now = wanted;
      try {
        const result = await post(`/progress?page=${page}`, now), code = result.ok ? null : result.failures?.[0]?.code || "no-answer";
        if (result.ok && wanted === now) wanted = null;
        if (code === "old-page") set({ ...state, replaced: true });
        else if (unsaved !== code) { unsaved = code; set({ ...state, unsaved }); } // 存不進去要說出來，不能當成存好了
      } catch { /* 連不上：留著，回來再存 */ }
    });
    return saving;
  }
  async function act(name, args = {}) {
    if (!ALWAYS.has(name)) {
      if (wanted !== null) await save();
      if (wanted !== null && unsaved) return { ok: false, failures: [{ device: "server", code: unsaved }] };
      if (wanted !== null) throw new Error("進度還沒存進後端");
    }
    return post(`/do/${name}`, { id: newId(), page, args }, gone.signal);
  }

  // ---- 寫入設定前，把欄位給人看；按了才寫 ----
  let asking = null;
  const askers = new Set(), ask = (next) => { asking = next; askers.forEach((fn) => fn()); };
  async function confirmed(name, options = {}) {
    const first = await act(name, options), stop = first.failures?.[0];
    if (stop?.code !== "config-confirm") return first;
    const yes = await new Promise((answer) => ask({ changes: stop.changes, copy: stop.copy, restore: stop.restore, answer }));
    ask(null);
    return yes ? act(name, { ...options, write: stop.token }) : { ok: false, cancelled: true, failures: [] };
  }
  const startDynamic = (options) => confirmed("startDynamic", options);
  /** 回到上一份設定 → { ok, stages }：那時候各關的量測結果。 */
  const restoreConfig = () => confirmed("restoreConfig");

  const calls = Object.fromEntries(ACTIONS.map((row) => { const [name, key] = row.split(":"); return [name, key ? (value) => act(name, value === undefined ? {} : { [key]: value }) : (args) => act(name, args)]; }));
  const press = (name, args) => act(name, args).catch(console.error);
  const test = {
    ...simShow(),
    inject: (key) => { press("sim.fault", { key }); return Boolean(state.dynamic); },
    place: (pieces) => press("sim.place", { pieces }),
    feel: (arm, lane) => state.sim?.feel?.[arm]?.[lane] || null,
    getFaults: () => state.sim?.faults || none, subscribeFaults: (fn) => { listeners.add(fn); return () => listeners.delete(fn); },
    toggleFault: (key) => press("sim.fault", { key, on: !state.sim.faults.includes(key) }),
    drop: (arm) => press("sim.drop", { arm }), toEdge: (arm) => press("sim.edge", { arm }),
  };
  const none = [];
  return {
    fake: false, sim, ...calls, homeArms: (ids, confirmed) => act("homeArms", { ids, confirmed }), startDynamic, restoreConfig, readShow,
    getState: () => state,
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    async load() { follow(); return { progress: hello.progress }; },
    saveProgress(progress) { wanted = progress; save(); },
    /** 匯入模型檔：直接送檔案，後端檢查過才留。回 { ok, id, had }。 */
    async importModel(file) {
      if (wanted !== null) await save();
      return getJson(`/models?name=${encodeURIComponent(file.name)}&page=${page}`, { method: "POST", signal: gone.signal, headers: { "content-type": "application/octet-stream", "x-v4": "1" }, body: file });
    },
    async listModels() { const got = await act("listModels"); if (!got.ok) throw new Error("listModels"); return got.models; },
    asking: { get: () => asking, subscribe: (fn) => { askers.add(fn); return () => askers.delete(fn); } },
    close: () => clearInterval(beat),
    ...(sim ? { test } : {}),
  };
}
