// 假資料：不連任何設備。每個動作只是等一下，再改自己記的狀態。
import { moveTip, solveDown, tipOf, toDeg } from "../arm/kinematics.js";
import { badSpeed, DEFAULT_DIRECTIONS, drawnFrame, planDown, planJog, planJoint, planPose, planTo, robotToWorld, toArm, worldToRobot } from "../arm/rules.js";
import { beltSpeed, fitArm, fitCamera, judgeArm, judgeCamera, pixelToWorld, STANDARD, worldToArm } from "../flow/measure.js";
import { CAMERA_CROSSES } from "../flow/targets.js";
import { ARMS, binFor, laneById, LANES } from "../scene/layout.js";
import { frameOf, project, TURNS } from "../scene/lens.js";
import { REST, waiting } from "../scene/motion.js";
import { allChecked, ARM_IDS, CAMERA_IDS, connectionReady, isBusy } from "./contract.js";
import { createFakeLine, LINE_FAULTS, PROGRESS_KEY } from "./fake-line.js";
import { cycleOf, LEAD_RIGHT, TRUTH, wobble } from "./line-sim.js";

const DEVICE_KEY = "robotarm-v4.fake-devices.3";

const TIMES = { claim: 250, camera: 900, link: 1100, home: 2600, homeFail: 1200, verify: 900, quick: 1200, view: 300, suction: 700, photo: 600, refine: 90, solve: 700, find: 900, model: 1100, watch: 2600, verdict: 500 };

// ---- 假現場：畫面不知道這些「真相」，只能量出來 ----
/** 吸盤剛好碰到皮帶時的手臂 Z，每一道不太一樣。 */
const CONTACT = { L4: -0.5, L3: 1.5, L2: 0.5, L1: 0 };
const SAFE = 110, DROP = 95; // 橫移、放開的高度
const TOPS = { tape: 16, eraser: 15 };
const NOISE = { main: 1.1, left: 0.6, right: 0.6 }; // 自動對中心差幾個像素
const truth = (arm, [x, y]) => { const at = worldToRobot(arm, { x, y, z: 0 }); return [at.x, at.y]; };
/** 還沒對點之前只能用底座的大概位置：差幾 mm，角度也差一點。 */
function rough(arm, world) {
  const [x, y] = truth(arm, world), a = (0.8 * Math.PI) / 180;
  return [x * Math.cos(a) - y * Math.sin(a) + 4, x * Math.sin(a) + y * Math.cos(a) - 3];
}
function predict(arm, world, points, saved) {
  if (saved && !points?.length) return truth(arm, world).map((value, k) => value + wobble(`${arm}${world}${k}`));
  const model = points?.length >= 3 && fitArm(points);
  if (model) return worldToArm(model, world);
  const base = rough(arm, world);
  if (!points?.length) return base;
  return base.map((value, k) => value + points.reduce((sum, p) => sum + p.arm[k] - rough(arm, p.world)[k], 0) / points.length);
}
const MODELS = [
  { id: "best-9", name: "best (9)", classes: ["tape", "eraser", "defect"], now: true },
  { id: "overhead-1", name: "overhead 1", classes: ["tape", "eraser"], now: false },
];
const HOME_POSE = [0, 0, 0, 0, 0, 0];
const REST_POSE = toDeg(solveDown(REST));
const waitPose = (arm) => toDeg(solveDown(waiting(arm)));

const freshArm = (port, pose = REST_POSE) => ({ port, link: "off", home: "no", pose, moving: null, suction: "off" });
const freshDevices = (session, before) => ({
  session, turns: TURNS, claimed: false, task: null, dynamic: null, item: null, watch: null, paper: {},
  cameras: Object.fromEntries(CAMERA_IDS.map((id) => [id, { state: "idle" }])),
  // 斷線或重開時手臂不會自己跑掉，停在原來的姿勢
  arms: { right: freshArm("COM3", before?.arms.right.pose), left: freshArm("COM5", before?.arms.left.pose) },
});

const half = (from, to) => from.map((value, index) => (value + to[index]) / 2);

/** 重新整理或斷線時，正在做的動作已經中斷：回到做之前，不當成完成。 */
function settle(devices) {
  const cameras = {}, arms = {};
  for (const id of CAMERA_IDS) cameras[id] = { state: devices.cameras[id].state === "busy" ? "idle" : devices.cameras[id].state };
  for (const id of ARM_IDS) {
    const arm = devices.arms[id];
    arms[id] = { ...arm, link: arm.link === "busy" ? "off" : arm.link, moving: null,
      home: arm.home === "busy" || arm.moving ? "no" : arm.home, // 不知道停在哪，要重新回原點
      pose: arm.moving ? half(arm.pose, arm.moving.to) : arm.pose };
  }
  return { ...devices, cameras, arms, task: null, item: null, watch: null, paper: devices.paper || {} };
}

const memoryStorage = () => {
  const map = new Map();
  return { getItem: (key) => map.get(key) ?? null, setItem: (key, value) => map.set(key, value) };
};

export function createFakeSource({ storage, now = () => Date.now(), wait = (ms) => new Promise((done) => setTimeout(done, ms)) } = {}) {
  let store = storage;
  try { store ??= globalThis.localStorage; } catch { /* 瀏覽器不給存 */ }
  store ??= memoryStorage();
  const read = (key) => { try { return JSON.parse(store.getItem(key)); } catch { return null; } };
  const write = (key, value) => { try { store.setItem(key, JSON.stringify(value)); } catch { /* 存不進去就只留在記憶體 */ } };

  const line = createFakeLine({ storage: store, now });
  const listeners = new Set();
  const faults = new Set(); // 例：camera.right、link.left、home.right、move.left；每個只發生一次
  const faultListeners = new Set();
  let faultList = [];
  let conf = { item: 0.5, eraser: 0.15, tape: 0.25 };
  let wiring = { cameras: { main: "cam-a", left: "cam-b", right: "cam-c" }, ports: { right: "COM3", left: "COM5" } };
  let tune = { arms: { right: { travel: 80, down: 50, hover: 40, safe: 100, radius: 137 }, left: { travel: 80, down: 50, hover: 40, safe: 100, radius: 137 } }, first: { right: "L3", left: "L2" } };
  let run = 0; // 斷線、重開、release 之後，前一輪還沒做完的動作作廢
  const day = () => new Date(now()).toLocaleDateString("sv-SE");
  const newSession = () => `${day()}#${now().toString(36)}`;

  let state = freshDevices(newSession());
  function set(next) { state = next; write(DEVICE_KEY, state); listeners.forEach((fn) => fn()); }
  const setCamera = (id, value) => set({ ...state, cameras: { ...state.cameras, [id]: { state: value } } });
  const setArm = (id, patch) => set({ ...state, arms: { ...state.arms, [id]: { ...state.arms[id], ...patch } } });
  const publishFaults = () => { faultList = [...faults]; faultListeners.forEach((fn) => fn()); };
  const senseNow = () => (faults.has("sense.bias") ? "bias" : faults.has("sense.jitter") ? "jitter" : null); // 鏡頭測速不準：一直到關掉為止
  const outOf = (name, value, min, max, unit) => (!Number.isFinite(value) ? refuse("server", "not-number", { name }) : value < min ? refuse("server", "out-of-range", { name, side: "min", limit: min, unit }) : value > max ? refuse("server", "out-of-range", { name, side: "max", limit: max, unit }) : null);
  const takeFault = (key) => { const hit = faults.delete(key); if (hit) publishFaults(); return hit; };
  /** 運轉不見了：手臂或後端突然沒了。 */
  const crash = (as) => { line.abort(as); };
  const odd = { trial: 0 };
  const result = (failures) => (failures.length ? { ok: false, failures } : { ok: true });
  const refuse = (device, code, extra) => ({ ok: false, failures: [{ device, code, ...extra }] });
  const notReady = (device) => refuse(device, "not-ready");
  const cancelled = { ok: false, cancelled: true, failures: [] };

  /** 手動動作共同的關卡：連好、回過原點、沒有別的動作、不在動態中、有確認。 */
  function gate(arm, confirmed) {
    const row = state.arms[arm], device = `arm.${arm}`;
    if (state.dynamic) return refuse(device, "dynamic");
    if (isBusy(state)) return refuse(device, "busy");
    if (!state.claimed || row?.link !== "on" || row.home !== "yes") return notReady(device);
    if (confirmed !== true) return refuse(device, "not-confirmed");
    return null;
  }
  /** plan 由 arm/rules.js 算出；不合範圍就完全不動。 */
  async function move(arm, speed, confirmed, plan) {
    const closed = gate(arm, confirmed);
    if (closed) return closed;
    const goal = badSpeed(speed) || plan(state.arms[arm].pose);
    if (!goal.ok) { const { ok, ...problem } = goal; return refuse(`arm.${arm}`, problem.code, problem); }
    const mine = run, from = state.arms[arm].pose, a = tipOf(from), b = tipOf(goal.to);
    const travel = Math.max(Math.hypot(b.x - a.x, b.y - a.y, b.z - a.z), ...goal.to.map((value, index) => Math.abs(value - from[index])));
    const ms = Math.round(Math.min(4000, 350 + (travel / speed) * 1000));
    const stuck = takeFault(`move.${arm}`);
    setArm(arm, { moving: { to: goal.to, ms } });
    await wait(stuck ? ms / 2 : ms);
    if (mine !== run) return cancelled;
    if (stuck) {
      setArm(arm, { moving: null, pose: half(from, goal.to), home: "fail" });
      return refuse(`arm.${arm}`, "move-failed");
    }
    setArm(arm, { moving: null, pose: goal.to });
    return { ok: true, before: a, after: b };
  }

  const lift = {}; // 量高度時紙下面墊到東西
  const contactOf = (lane) => CONTACT[lane] + (lift[lane] || 0);
  const laneUnder = (arm, at) => { const { y } = robotToWorld(arm, at); return LANES.reduce((best, lane) => (Math.abs(lane.center - y) < Math.abs(best.center - y) ? lane : best)).id; };
  const setPaper = (key, shift) => { const { [key]: old, ...rest } = state.paper; set({ ...state, paper: shift ? { ...rest, [key]: shift } : rest }); };

  /** 一段一段走，全部走完才算到。legs：[{ to（度）, ms }]。 */
  async function walk(arm, legs) {
    const mine = run;
    for (const { to, ms } of legs) {
      setArm(arm, { moving: { to, ms } });
      await wait(ms);
      if (mine !== run) return false;
      setArm(arm, { moving: null, pose: to });
    }
    return true;
  }
  /** 升高 → 繞過去 → 降下。 */
  function route(arm, target, zone) {
    const goal = planDown(arm, target, zone);
    if (!goal.ok) return goal;
    const pose = state.arms[arm].pose, from = tipOf(pose), legs = [];
    const up = from.z < SAFE - 1 && Math.hypot(from.x - target.x, from.y - target.y) > 1 ? moveTip(pose, { ...from, z: SAFE }) : null;
    if (up) legs.push({ to: up, ms: 450 });
    const over = planDown(arm, { ...target, z: SAFE }, zone);
    if (over.ok && target.z < SAFE) legs.push({ to: over.to, ms: 900 });
    legs.push({ to: goal.to, ms: 600 });
    return { ok: true, legs };
  }
  /** 只用鏡頭的動作。 */
  function cameraGate(id) {
    if (state.dynamic) return refuse(`camera.${id}`, "dynamic");
    if (isBusy(state)) return refuse(`camera.${id}`, "busy");
    return state.claimed && state.cameras[id]?.state === "ok" ? null : notReady(`camera.${id}`);
  }
  /** 做一件要等一下的事；中途斷線或重開就作廢。 */
  async function during(task, ms, more) {
    const mine = run;
    set({ ...state, task, ...more });
    await wait(ms);
    if (mine !== run) return false;
    set({ ...state, task: null });
    return true;
  }

  /** 手上那件做完了。手臂停在等待點；報錯停住的那支要重新回原點。 */
  async function closeRun(id) {
    if (!state.dynamic || state.dynamic.run !== id) return cancelled;
    const { issues } = await Promise.resolve(line.peek()), stopped = issues.find((one) => one.code === "arm-stopped")?.arm;
    const arms = Object.fromEntries(ARM_IDS.map((arm) => [arm, { ...state.arms[arm], pose: state.dynamic.mode === "check" ? state.arms[arm].pose : waitPose(arm), ...(arm === stopped ? { home: "fail" } : {}) }]));
    set({ ...state, dynamic: null, arms });
    return { ok: true };
  }

  return {
    fake: true,
    getState: () => state,
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },

    async load() {
      const saved = read(DEVICE_KEY);
      // 同一天、同一次開機才接續；隔天就是新的一次
      if (saved?.session?.startsWith(`${day()}#`) && saved.cameras && saved.arms) state = settle(saved);
      // 重新整理網頁時，動態程式還在後端跑；已經停了才清掉
      if (state.dynamic && (!line.active() || line.run().id !== state.dynamic.run)) state = { ...state, dynamic: null };
      else if (state.dynamic?.ending) wait(line.msLeft()).then(() => closeRun(state.dynamic.run));
      write(DEVICE_KEY, state);
      return { progress: read(PROGRESS_KEY) };
    },
    saveProgress(progress) { write(PROGRESS_KEY, progress); },

    async claim(checks) {
      if (!allChecked(checks)) return notReady("server");
      const mine = run;
      await wait(TIMES.claim);
      if (mine !== run) return cancelled;
      set({ ...state, claimed: true });
      return { ok: true };
    },

    async scanCameras() {
      if (!state.claimed) return notReady("server");
      if (state.dynamic) return refuse("server", "dynamic");
      if (isBusy(state)) return refuse("server", "busy");
      const mine = run;
      // 和現有後端一樣：掃描會讓兩臂斷線
      set({ ...state,
        cameras: Object.fromEntries(CAMERA_IDS.map((id) => [id, { state: "busy" }])),
        arms: Object.fromEntries(ARM_IDS.map((id) => [id, { ...state.arms[id], link: "off", home: "no", suction: "off" }])) });
      const failures = [];
      for (const id of CAMERA_IDS) {
        await wait(TIMES.camera);
        if (mine !== run) return cancelled;
        const missing = takeFault(`camera.${id}`);
        setCamera(id, missing ? "fail" : "ok");
        if (missing) failures.push({ device: `camera.${id}`, code: "camera-missing" });
      }
      return result(failures);
    },

    async connectArms(ids = ARM_IDS) {
      if (!state.claimed) return notReady("server");
      const mine = run;
      const failures = [];
      for (const id of ARM_IDS.filter((arm) => ids.includes(arm))) {
        setArm(id, { link: "busy", home: "no" });
        await wait(TIMES.link);
        if (mine !== run) return cancelled;
        const lost = takeFault(`link.${id}`);
        setArm(id, { link: lost ? "fail" : "on" });
        if (lost) failures.push({ device: `arm.${id}`, code: "arm-unreachable" });
      }
      return result(failures);
    },

    async homeArms(ids = ARM_IDS) {
      if (state.dynamic) return refuse("server", "dynamic");
      if (isBusy(state)) return refuse("server", "busy");
      const mine = run;
      for (const id of ARM_IDS.filter((arm) => ids.includes(arm))) {
        if (state.arms[id].link !== "on") return notReady(`arm.${id}`);
        const stuck = takeFault(`home.${id}`), from = state.arms[id].pose;
        setArm(id, { home: "busy", moving: { to: HOME_POSE, ms: TIMES.home } });
        await wait(stuck ? TIMES.homeFail : TIMES.home);
        if (mine !== run) return cancelled;
        setArm(id, { home: stuck ? "fail" : "yes", moving: null, pose: stuck ? half(from, HOME_POSE) : HOME_POSE });
        // 一支沒回到原點，另一支就不要再動
        if (stuck) return refuse(`arm.${id}`, "home-failed");
      }
      return { ok: true };
    },

    async verifyConnection() {
      const mine = run;
      await wait(TIMES.verify);
      if (mine !== run) return cancelled;
      return connectionReady(state) ? { ok: true } : notReady("server");
    },

    async quickCheck() {
      const mine = run;
      await wait(TIMES.quick);
      return mine === run ? { ok: true } : cancelled;
    },

    async release() {
      if (state.dynamic) return refuse("server", "dynamic");
      run += 1; set(freshDevices(state.session, state)); return { ok: true };
    },

    async viewCamera(id) {
      if (state.cameras[id]?.state !== "ok") return notReady(`camera.${id}`);
      if (state.dynamic && id !== "main") return refuse(`camera.${id}`, "dynamic"); // 動態程式只用主鏡頭
      await wait(TIMES.view);
      return { ok: true };
    },

    jog: ({ arm, dir, step, speed, confirmed, zone, paper }) => move(arm, speed, confirmed, (from) => {
      if (paper && (dir[1] !== "Z" || step > 1)) return { ok: false, code: "out-of-range", name: "步距", side: "max", limit: 1, unit: "mm" };
      const plan = planJog(arm, from, dir, step, zone);
      return zone === "belt" && dir === "-Z" && plan.ok && plan.xyz.z < contactOf(laneUnder(arm, plan.xyz)) - 1.01 ? { ok: false, code: "touching" } : plan;
    }),
    jogJoint: ({ arm, joint, step, speed, confirmed }) => move(arm, speed, confirmed, (from) => planJoint(arm, from, joint, step)),
    movePose: ({ arm, pose, speed, confirmed }) => move(arm, speed, confirmed, () => planPose(arm, pose)),
    moveTo: ({ arm, world, speed, confirmed }) => move(arm, speed, confirmed, (from) => (world.z < 0 ? { ok: false, code: "touching" } : planTo(arm, from, toArm(drawnFrame(arm), world)))),

    async suction({ arm, action, confirmed }) {
      const closed = action === "off" ? (state.dynamic ? refuse(`arm.${arm}`, "dynamic") : isBusy(state) ? refuse(`arm.${arm}`, "busy") : state.arms[arm]?.link === "on" ? null : notReady(`arm.${arm}`)) : gate(arm, confirmed); // 關隨時能按
      if (closed) return closed;
      const mine = run;
      set({ ...state, task: `suction.${arm}` });
      await wait(TIMES.suction);
      if (mine !== run) return cancelled;
      set({ ...state, task: null, arms: { ...state.arms, [arm]: { ...state.arms[arm], suction: action } } });
      return { ok: true };
    },

    // ---- 第 3 關 ----
    async freezeCamera({ camera }) {
      const closed = cameraGate(camera);
      if (closed) return closed;
      const dark = takeFault(`photo.${camera}`), moved = takeFault(`paper.${camera}`);
      if (!(await during(`photo.${camera}`, TIMES.photo))) return cancelled;
      if (dark) return refuse(`camera.${camera}`, "no-cross");
      setPaper(`camera.${camera}.4`, moved ? (camera === "main" ? [7, 6] : [16, 14]) : null); // 重拍時紙已經貼正
      return { ok: true, shot: { id: `${camera}#${now().toString(36)}`, url: null, size: frameOf(camera) } };
    },
    async refinePoint({ camera, pixel }) {
      const mine = run;
      await wait(TIMES.refine);
      if (mine !== run) return cancelled;
      const { fit, check } = CAMERA_CROSSES[camera];
      let best = null;
      for (const { id, x, y } of [...fit, ...check]) {
        const [dx, dy] = state.paper[`camera.${camera}.${id}`] || [0, 0], at = project(camera, [x + dx, y + dy, 0]);
        const gap = Math.hypot(at[0] - pixel[0], at[1] - pixel[1]);
        if (gap < 22 && (!best || gap < best.gap)) best = { gap, pixel: at.map((value, k) => value + NOISE[camera] * wobble(`${camera}${id}${k}`)) };
      }
      return { ok: true, found: Boolean(best), pixel: best?.pixel || pixel };
    },
    async solveCamera({ camera, points, checks }) {
      const mine = run;
      await wait(TIMES.solve);
      return mine === run ? { ok: true, result: judgeCamera(camera, points, checks) } : cancelled;
    },
    async checkCamera({ camera, calibration, point }) {
      const mine = run, bumped = takeFault(`bump.${camera}`);
      await wait(TIMES.solve);
      if (mine !== run) return cancelled;
      const model = calibration || fitCamera(CAMERA_CROSSES[camera].fit.map(({ x, y }) => ({ world: [x, y], pixel: project(camera, [x, y, 0]) })));
      const [x, y] = pixelToWorld(model, point.pixel);
      const error = Math.hypot(x - point.world[0], y - point.world[1]) + (bumped ? 8 : 0), limit = STANDARD.camera[camera];
      return { ok: true, result: { pass: error <= limit, limit, error } };
    },

    // ---- 第 4 關 ----
    async goWorld({ arm, world, height, points, saved, zone = "belt", cross, lane, speed, confirmed }) {
      const closed = gate(arm, confirmed);
      if (closed) return closed;
      const want = predict(arm, world, points, saved);
      const plan = badSpeed(speed) || route(arm, { x: want[0], y: want[1], z: height }, zone);
      if (!plan.ok) { const { ok, ...problem } = plan; return refuse(`arm.${arm}`, problem.code, problem); }
      if (cross) setPaper(`arm.${arm}.${cross}`, takeFault(`${cross.startsWith("fit") ? "cross" : "check"}.${arm}`) ? [6, 5] : [0.7 * wobble(`${arm}${cross}x`), 0.7 * wobble(`${arm}${cross}y`)]); // 貼紙本來就會差一點點
      if (lane) lift[lane] = takeFault(`height.${arm}`) ? 7 : 0;
      return (await walk(arm, plan.legs)) ? { ok: true, want } : cancelled;
    },
    async solveArm({ points }) {
      const mine = run;
      await wait(TIMES.solve);
      return mine === run ? { ok: true, result: judgeArm(points) } : cancelled;
    },

    // ---- 第 5 關 ----
    async findItem({ arm, lane, product }) {
      const closed = cameraGate(arm);
      if (closed) return closed;
      const hidden = takeFault("find"), id = `item-${now().toString(36)}`;
      const x = Math.round((arm === "right" ? 840 : 993) + 12 * wobble(id)), y = Math.round(laneById[lane].center + 5 * wobble(`${id}y`));
      const item = { id, product, bad: false, arm, lane, x, y, at: "belt", bin: null };
      if (!(await during(`find.${arm}`, TIMES.find, { item: hidden ? null : item }))) return cancelled;
      return hidden ? refuse(`camera.${arm}`, "not-found") : { ok: true, item: { product, lane, x, y } };
    },
    async pickOnce({ arm, item, speed, confirmed }) {
      const closed = gate(arm, confirmed);
      if (closed) return closed;
      const bin = binFor(arm, item.product), top = TOPS[item.product];
      const at = worldToRobot(arm, { x: item.x, y: item.y, z: 0 }), box = worldToRobot(arm, { x: bin.x, y: bin.y, z: 0 });
      const poses = {}, spots = { above: [at, SAFE, "belt"], down: [at, top, "belt"], over: [box, SAFE, "bin"], drop: [box, DROP, "bin"] };
      for (const [name, [spot, z, zone]] of Object.entries(spots)) {
        const plan = badSpeed(speed) || planDown(arm, { ...spot, z }, zone);
        if (!plan.ok) { const { ok, ...problem } = plan; return refuse(`arm.${arm}`, problem.code, problem); }
        poses[name] = plan.to;
      }
      const missed = takeFault("miss"), dropped = takeFault("drop"), mine = run;
      const put = (place, suction) => set({ ...state, item: state.item && { ...state.item, at: place, bin: [bin.x, bin.y] }, arms: { ...state.arms, [arm]: { ...state.arms[arm], suction } } });
      const go = (name, ms) => walk(arm, [{ to: poses[name], ms }]);
      set({ ...state, task: `pick.${arm}` });
      if (!(await go("above", 800)) || !(await go("down", 450))) return cancelled;
      put(missed ? "belt" : "held", "on");
      await wait(250);
      if (mine !== run || !(await go("above", 450))) return cancelled;
      if (dropped && !missed) {
        if (!(await walk(arm, [{ to: half(poses.above, poses.over), ms: 500 }]))) return cancelled;
        put("floor", "on");
      }
      if (!(await go("over", 900)) || !(await go("drop", 300))) return cancelled;
      put(missed ? "belt" : dropped ? "floor" : "bin", "off");
      await wait(300);
      if (mine !== run || !(await go("over", 300)) || !(await walk(arm, [{ to: HOME_POSE, ms: 900 }]))) return cancelled;
      set({ ...state, task: null });
      return { ok: true };
    },

    // ---- 第 6 關 ----
    async listModels() { return MODELS.map((one) => ({ ...one, classes: [...one.classes] })); },
    async importModel(file) {
      if (state.dynamic) return refuse("server", "dynamic");
      if (!/\.pt$/i.test(file.name)) return refuse("server", "model-file");
      const id = file.name.replace(/\.pt$/i, ""), had = MODELS.some((one) => one.id === id);
      if (!had) MODELS.push({ id, name: id, classes: ["tape", "eraser", "defect"], now: false });
      return { ok: true, id, had };
    },
    async useModel({ id }) {
      if (state.dynamic) return refuse("server", "dynamic");
      if (isBusy(state)) return refuse("server", "busy");
      const model = MODELS.find((one) => one.id === id), broken = takeFault("model");
      if (!(await during("model", TIMES.model))) return cancelled;
      if (!model || broken) return refuse("server", "model-broken");
      const missing = ["tape", "eraser", "defect"].filter((name) => !model.classes.includes(name));
      return missing.length ? refuse("server", "model-short", { missing }) : { ok: true };
    },
    async judgeNext({ expect: { product, bad, lane } }) {
      const closed = cameraGate("main");
      if (closed) return closed;
      const blur = takeFault("blur"), wrong = !blur && takeFault("wrong");
      const watch = { id: `watch-${now().toString(36)}-${lane}`, product, bad, lane, ms: TIMES.watch, verdict: null };
      const verdict = blur ? "unknown" : bad !== wrong ? "defect" : "good";
      if (!(await during("watch", TIMES.watch, { watch }))) return cancelled;
      if (!(await during("watch", TIMES.verdict, { watch: { ...watch, verdict } }))) return cancelled;
      return { ok: true, verdict };
    },

    // ---- 第 7 關 ----
    async measureBelt() {
      const closed = cameraGate("main");
      if (closed) return closed;
      const none = takeFault("belt.none"), key = `belt-${now().toString(36)}`, sense = senseNow();
      const watch = none ? null : { id: key, product: "eraser", bad: false, lane: "L3", ms: 1500, verdict: null };
      if (!(await during("belt", none ? 1500 : 1900, { watch }))) return cancelled;
      set({ ...state, watch: null });
      if (none) return refuse("camera.main", "no-eraser");
      const off = sense === "bias" ? 1.1 : sense === "jitter" ? 1 + 0.15 * wobble(`${key}${(odd.trial += 1)}`) : 1;
      return { ok: true, speed: Math.round(TRUTH.belt * off * 100) / 100 };
    },
    async timeBelt({ distance, seconds }) {
      const wrong = outOf("距離", distance, 200, 3000, "mm") || outOf("秒數", seconds, 3, 600, "秒") || outOf("帶速", beltSpeed(distance, seconds), 5, 50, "mm/s");
      return wrong || { ok: true, trial: { speed: beltSpeed(distance, seconds), seconds: Math.round(seconds * 100) / 100, distance } };
    },
    /** 假資料不寫設定檔，所以沒有上一份。 */
    async restoreConfig() { return refuse("server", "no-history"); },
    async listDevices() {
      if (state.dynamic) return refuse("server", "dynamic");
      run += 1; set(freshDevices(state.session, state));
      await wait(TIMES.view);
      return { ok: true, cameras: ["cam-a", "cam-b", "cam-c"].map((id, n) => ({ id, name: `USB 鏡頭 ${n + 1}`, picture: false })), ports: [{ name: "COM3", word: "" }, { name: "COM5", word: "" }], now: wiring };
    },
    async setDevices({ cameras, ports }) {
      const next = { cameras: cameras || wiring.cameras, ports: ports || wiring.ports }, same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
      const changed = { cameras: !same(next.cameras, wiring.cameras), ports: !same(next.ports, wiring.ports) };
      wiring = next;
      return { ok: true, changed, now: wiring };
    },
    async tryVision() { return cameraGate("main") || { ok: true }; },
    async getConf() { return { ok: true, conf: { ...conf }, limits: { item: [0.2, 0.9], eraser: [0.1, 0.9], tape: [0.1, 0.9] } }; },
    async setConf({ conf: next }) { conf = { ...next }; return { ok: true, conf }; },
    async getTune() { return { ok: true, tune, limits: { travel: [20, 80], down: [10, 50], hover: [25, 60], safe: [80, 120], radius: [110, 170] }, belt: [5, 50] }; },
    async setLead({ lead }) { return state.dynamic ? { ok: true, lead } : refuse("server", "not-ready"); },
    async switchRun() { return refuse("server", "bad-request"); }, // 運轉中換模式只有接後端才有
    async cameraWindow() { return state.dynamic ? { ok: true } : refuse("camera.main", "not-ready"); },
    async setTune({ arms, first }) { tune = { arms, first }; return { ok: true, tune }; },
    async typeBelt({ speed }) { return outOf("帶速", speed, 5, 50, "mm/s") || { ok: true, speed: Math.round(speed * 100) / 100 }; },
    async timeArm({ arm, lane, product = "eraser", speed, confirmed }) {
      const closed = gate(arm, confirmed);
      if (closed) return closed;
      const bin = binFor(arm, product), at = worldToRobot(arm, { x: ARMS[arm].pickX, y: laneById[lane].center, z: 0 }), box = worldToRobot(arm, { x: bin.x, y: bin.y, z: 0 });
      const poses = {};
      for (const [name, [spot, z, zone]] of Object.entries({ above: [at, 60, "belt"], down: [at, TOPS[product], "belt"], lift: [at, SAFE, "belt"], over: [box, SAFE, "bin"], drop: [box, DROP, "bin"] })) {
        const plan = badSpeed(speed) || planDown(arm, { ...spot, z }, zone);
        if (!plan.ok) { const { ok, ...problem } = plan; return refuse(`arm.${arm}`, problem.code, problem); }
        poses[name] = plan.to;
      }
      const slow = takeFault(`time.${arm}`), mine = run, seed = `${arm}${(odd.trial += 1)}${now()}`;
      set({ ...state, task: `time.${arm}` });
      const legs = [["above", 420], ["down", slow ? 700 : 340], ["lift", 260], ["over", 520], ["drop", 180], ["over", 180], ["above", 520]];
      if (!(await walk(arm, legs.map(([name, ms]) => ({ to: poses[name], ms })))) || mine !== run) return cancelled;
      set({ ...state, task: null });
      const descend = TRUTH[arm].down + (slow ? 0.27 : 0) + 0.02 * wobble(seed), round = (value) => Math.round(value * 100) / 100;
      return { ok: true, trial: { descend: round(descend), cycle: round(cycleOf(arm) + (slow ? 0.27 : 0) + 0.12 * wobble(`${seed}c`)) } };
    },

    // ---- 第 8 關與展示 ----
    async startDynamic({ mode, belt = TRUTH.belt, lead = LEAD_RIGHT, toBox = true, live = false, auto = false, confirmed, calibrated }) {
      if (calibrated !== true) return refuse("server", "not-calibrated");
      if (state.dynamic) return refuse("server", "dynamic");
      if (isBusy(state)) return refuse("server", "busy");
      if (!connectionReady(state)) return notReady("server");
      if (confirmed !== true) return refuse("server", "not-confirmed");
      const id = line.start({ mode, belt: TRUTH.belt, speed: belt, lead: { ...lead }, toBox, live, auto, sense: senseNow() });
      set({ ...state, dynamic: { mode, ending: false, run: id } });
      if (auto) for (const key of [...faults]) if (LINE_FAULTS[key] && line.inject(key)) takeFault(key);
      return { ok: true, run: id };
    },
    async endDynamic() {
      if (!state.dynamic || state.dynamic.ending) return notReady("server");
      const mine = state.dynamic.run;
      line.end();
      set({ ...state, dynamic: { ...state.dynamic, ending: true } });
      await wait(line.msLeft());
      return closeRun(mine);
    },
    readShow: line.read,

    // ---- 只有假資料才有：給測試面板用 ----
    test: {
      directions: DEFAULT_DIRECTIONS,
      /** 「這關過」「全部過」用的假結果。 */
      timing: { belt: { speed: TRUTH.belt, trials: [] }, arms: Object.fromEntries(ARM_IDS.map((arm) => [arm, { descend: TRUTH[arm].down, cycle: cycleOf(arm), trials: [] }])) },
      dynamic: { lead: { ...LEAD_RIGHT } },
      /** 假裝有人把這幾件放上皮帶。先按好的狀況會發生在第一件合適的東西上。 */
      place(pieces) {
        for (const piece of pieces) {
          const key = [...faults].find((one) => LINE_FAULTS[one] && (!LINE_FAULTS[one].bad || piece.bad) && (!LINE_FAULTS[one].arm || LINE_FAULTS[one].arm === laneById[piece.lane].arm));
          if (key) takeFault(key);
          line.place(piece, key && LINE_FAULTS[key].kind);
        }
      },
      inject: (key) => line.inject(key),
      isBroken: line.isBroken,
      setBroken: line.setBroken,
      /** 量高度時，假裝手上那張紙的感覺：loose 拉得動、snug 剛好卡住、tight 壓太緊。真的要用手感覺。 */
      feel(arm, lane) {
        const gap = tipOf(state.arms[arm].pose).z - contactOf(lane);
        return gap > 0.55 ? "loose" : gap > -0.55 ? "snug" : "tight";
      },
      getFaults: () => faultList,
      subscribeFaults(fn) { faultListeners.add(fn); return () => faultListeners.delete(fn); },
      toggleFault(key) { if (!faults.delete(key)) faults.add(key); publishFaults(); },
      /** 模擬重開：設備狀態全部回到未連線，換一個 session。手臂停在原來的姿勢；fresh 連姿勢也重來。 */
      restart({ fresh = false } = {}) { run += 1; crash({ code: "closed" }); line.setBroken(false); odd.wild = 0; faults.clear(); publishFaults(); set(freshDevices(`${newSession()}.${run}`, fresh ? null : state)); },
      /** 手臂的線突然掉了。 */
      drop(id) {
        if (state.arms[id].link !== "on") return;
        run += 1;
        crash({ code: "arm-lost", arm: id });
        const calm = settle(state);
        set({ ...calm, dynamic: null, arms: { ...calm.arms, [id]: { ...calm.arms[id], link: "lost", home: "no", suction: "off" } } });
      },
      /** 把手臂直接擺到範圍邊緣，再往外走一步就會超出。 */
      toEdge(id) {
        const arm = state.arms[id];
        if (arm.home !== "yes" || isBusy(state)) return;
        const pose = moveTip(HOME_POSE, { x: 278, y: 0, z: 150 });
        setArm(id, { pose });
      },
      /** 直接把設備設成連好的樣子，用來看後面的關。 */
      connected() {
        run += 1; crash();
        set({ ...state, claimed: true, task: null, dynamic: null, item: null, watch: null,
          cameras: Object.fromEntries(CAMERA_IDS.map((id) => [id, { state: "ok" }])),
          arms: Object.fromEntries(ARM_IDS.map((id) => [id, { ...state.arms[id], link: "on", home: "yes", pose: HOME_POSE, moving: null, suction: "off" }])) });
      },
    },
  };
}
