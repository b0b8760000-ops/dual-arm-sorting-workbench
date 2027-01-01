// 第 4 關「手臂」：一支一支做。對十字 → 核對 → 紙片量皮帶高度 → 吸取點與收集盒。每做完一項就存。
// quick＝沿用上次：每支只核對一個十字。
import { useEffect, useRef, useState } from "react";
import { tipOf } from "../arm/kinematics.js";
import { DEFAULT_DIRECTIONS, drawnFrame, planDown, toRaw, toWorld, worldToRobot } from "../arm/rules.js";
import { ARM_IDS, connectionReady, isBusy } from "../data/contract.js";
import { ARMS, binFor } from "../scene/layout.js";
import { fitArm, judgeArmCheck, judgeHeights, STANDARD, worldToArm } from "./measure.js";
import { stepMark, stepsDone, worldDirections } from "./progress.js";
import { onlyGood, quickPlan } from "./quick.js";
import { ARM_PARTS } from "./steps.js";
import { ARM_CROSSES, FIT_START, lanesFrom, lanesOfArm, PRODUCTS } from "./targets.js";
import { useJob } from "./use-job.js";

export const AIM_SPEED = 20;
const SETTLE = 500; // 剛到位的這段時間按「對準了」不算，免得沒對準就記下來（毫秒）
const HOVER = 15, PAPER = 10, OVER = 60, BIN_HEIGHT = 95; // 離皮帶：對十字、開始量高度、走到吸取點、放開（mm）
const START = { stage: "go", spot: 0, recs: {}, went: null, heights: {}, result: null, extra: 0, bins: {} };

export function useArmStage({ source, devices, progress, active, away, quick, onStep, onError, onUndo, onQuick, onRedo, onRedoPart, onNeedConnection }) {
  const ready = connectionReady(devices), moving = isBusy(devices);
  const job = useJob({ devices, ready, busy: moving, onNeedConnection }), busy = moving || job.working;
  const arrived = useRef(0), fresh = () => performance.now() - arrived.current < SETTLE;
  const [pickedArm, setPickedArm] = useState("right");
  const [raw, setRaw] = useState(START); // 只屬於現在這一項；換項目就從頭
  const [people, setPeople] = useState(false), [hand, setHand] = useState(false);
  const [size, setSize] = useState(1);
  const [pickX, setPickX] = useState(null);
  const [checked, setChecked] = useState({}); // 快速核對：{ right: { pass, error } }；沒過的也記住

  const row = progress.stages.arm, saved = quick ? row.last?.data : row.data;
  const done = (arm, part) => (quick ? Boolean(checked[arm]?.pass) : Boolean(stepMark(progress, "arm", `${arm}.${part}`)));
  const todo = (arm) => (quick ? (checked[arm]?.pass ? null : "check") : ARM_PARTS.find((part) => !done(arm, part)) || null);
  const arm = todo(pickedArm) ? pickedArm : ARM_IDS.find(todo) || pickedArm;
  const part = todo(arm);
  const own = saved?.[arm] || {};
  const key = `${arm}.${part}`, live = useRef(key);
  live.current = key;
  const state = raw.key === key ? raw : START;
  const patch = (next) => setRaw((old) => (live.current !== key ? old : { ...(old.key === key ? old : START), ...next, key }));

  // 換手臂、換項目、斷線、停在半路：還沒存的那一項重來，確認也不算
  const restart = () => { setRaw(START); setPeople(false); setHand(false); setPickX(null); job.setNote(null); };
  useEffect(restart, [arm, part, active]);
  useEffect(() => { if (!ready && !busy) { restart(); setChecked({}); } }, [ready, busy]);
  useEffect(() => { restart(); setChecked({}); }, [progress.group, quick]); // 換了一組：別組核對過的不算
  useEffect(() => { if (!active) { setChecked({}); setPickedArm("right"); } }, [active]);
  useEffect(() => { if (away) { setPeople(false); setHand(false); } }, [away]); // 去開了別的工具：之前的確認不算

  const lanes = Object.fromEntries(lanesFrom(progress.stages.camera.data || progress.stages.camera.last?.data, devices.frames).map((lane) => [lane.id, lane]));
  const directions = worldDirections(progress, arm) || DEFAULT_DIRECTIONS[arm];
  const at = devices.arms[arm].xyz || tipOf(devices.arms[arm].pose); // 後端給手臂自己回報的位置
  const points = part === "points" ? Object.values(state.recs) : own.points || null;
  const move = (options) => job.act(() => source.goWorld({ arm, points, saved: quick, speed: AIM_SPEED, confirmed: people, ...options }), people);

  // ---- 十字 ----
  const crosses = part === "points" ? ARM_CROSSES[arm].fit.slice(0, FIT_START + state.extra) : part === "check" ? ARM_CROSSES[arm].check.slice(0, quick ? 1 : 2) : [];
  const kind = part === "points" ? "fit" : "check";
  const target = (state.stage === "aim" && crosses.find((one) => one.id === state.aim)) || crosses.find((one) => !state.recs[one.id]) || null;
  const toCross = async (one, recs = state.recs) => {
    const got = await job.act(() => source.goWorld({ arm, points: part === "points" ? Object.values(recs) : own.points || null, saved: quick, world: [one.x, one.y], height: HOVER, cross: `${kind}.${one.id}`, speed: AIM_SPEED, confirmed: people }), people);
    if (got) { arrived.current = performance.now(); patch({ stage: "aim", aim: one.id, went: got.want }); setSize(1); }
  };
  const solvePoints = async (recs) => {
    patch({ stage: "solve" });
    const got = await job.act(() => source.solveArm({ arm, points: Object.values(recs) }));
    patch(got ? { stage: "result", result: got.result } : { stage: "go" });
  };
  const aligned = () => {
    if (state.stage !== "aim" || busy || !target || fresh()) return;
    const here = [at.x, at.y];
    const rec = part === "points" ? { id: target.id, world: [target.x, target.y], arm: here } : { id: target.id, error: Math.hypot(here[0] - state.went[0], here[1] - state.went[1]) };
    const all = { ...state.recs, [target.id]: rec }, recs = Object.fromEntries(crosses.filter((one) => all[one.id]).map((one) => [one.id, all[one.id]])); // 照編號排
    patch({ recs, stage: "go" });
    const next = crosses.find((one) => !recs[one.id]);
    if (next) toCross(next, recs);
    else if (part === "points") solvePoints(recs);
    else {
      const result = judgeArmCheck(Object.values(recs));
      patch({ recs, stage: "result", result });
      onError(arm, Math.max(...result.checks.map((one) => one.error)));
    }
  };

  // ---- 快速核對：這一支看完了，接下來呢 ----
  const verdict = quick && state.result ? { pass: state.result.pass, error: state.result.checks[0].error, high: state.result.high } : null;
  const plan = quick ? quickPlan(ARM_IDS, checked, arm, verdict) : null;

  // ---- 高度 ----
  const mine = lanesOfArm(arm);
  const lane = part === "height" ? mine.find((id) => state.heights[id] === undefined) || null : null;
  const lineX = pickX ?? own.pickX ?? ARMS[arm].pickX;

  // ---- 吸取點：兩道都搆得到的範圍 ----
  const model = own.points && fitArm(own.points);
  const canReach = (x, id) => {
    const world = [x, lanes[id].center], spot = model ? worldToArm(model, world) : (({ x: a, y: b }) => [a, b])(worldToRobot(arm, { x, y: world[1], z: 0 }));
    return planDown(arm, { x: spot[0], y: spot[1], z: (own.heights?.[id] ?? 0) + 14 }, "belt").ok;
  };
  const reach = part !== "place" ? null : (() => {
    const good = [];
    for (let x = 700; x <= 1160; x += 5) if (mine.every((id) => canReach(x, id))) good.push(x);
    const edges = mine.map((id) => lanes[id]);
    return { from: good[0] ?? 0, to: good[good.length - 1] ?? 0, x: lineX, y0: Math.min(...edges.map((one) => one.y0)), y1: Math.max(...edges.map((one) => one.y1)) };
  })();
  const blocked = part === "place" ? mine.filter((id) => !canReach(lineX, id)) : [];
  const bin = part === "place" && state.stage !== "go" ? PRODUCTS.find((id) => !state.bins[id]) || null : null;
  const box = bin && binFor(arm, bin);

  const save = (data) => onStep(`${arm}.${part}`, { [arm]: { ...(row.data?.[arm] || {}), ...data } });
  const canBead = (id) => !busy && (state.stage === "go" || (state.stage === "aim" && id !== target?.id));
  const actions = {
    go: () => toCross(target),
    /** 點編號：直接到那一個十字。做過的也能再對一次。 */
    toBead: (id) => { if (canBead(id)) toCross(crosses.find((one) => one.id === id)); },
    aligned,
    /** 按一下走一小步，走完才能再按。方向是世界方向。 */
    nudge: async (dir, step = size) => {
      if (busy) return;
      const zone = part === "place" ? "bin" : "belt", sure = part === "height" ? hand : people; // 量高度時人要拿著紙，確認的是手的位置
      await job.act(() => source.jog({ arm, dir: toRaw(directions, dir), step, speed: AIM_SPEED, confirmed: sure, zone, ...(part === "height" ? { paper: true } : {}) }), sure);
    },
    /** 快速核對：十字對得準，但吸盤離皮帶不是約 15 mm。高度是載入的，錯了會壓到皮帶，這一支要重做。 */
    wrongHeight: () => { if (quick && state.stage === "aim" && !busy && !fresh()) patch({ stage: "result", result: { pass: false, high: true, limit: STANDARD.arm.check, checks: [{ id: target.id, error: 0 }], blame: { id: target.id, error: 0 } } }); },
    addPoint: () => patch({ extra: state.extra + 1, result: null, stage: "go" }),
    /** 沒過：只重來那一個。人要過去貼紙，所以重新確認。 */
    again: () => {
      if (verdict?.pass) { setChecked(onlyGood(plan.all)); return; } // 這一支過了：回去再核對沒過的那一支
      const { [state.result.blame.id]: gone, ...recs } = state.recs;
      patch({ recs, result: null, stage: "go" });
      setPeople(false);
    },
    /** 這一支沒過，先記住，去核對另一支。 */
    later: () => { setChecked(plan.all); setPickedArm(plan.next); },
    redoPart: () => onRedoPart(plan.good),
    repoint: () => onUndo([`${arm}.points`, `${arm}.check`]),
    keepPoints: () => { const { points: errors, limit } = state.result; save({ points: Object.values(state.recs), errors, limit }); },
    keepCheck: () => {
      if (!state.result?.pass) return;
      if (!quick) { save({ checks: state.result.checks }); return; }
      setChecked(plan.all);
      if (plan.good.length === ARM_IDS.length) onQuick();
    },
    toLane: async () => { const got = await move({ world: [ARMS[arm].pickX, lanes[lane].center], height: PAPER, lane }); if (got) { patch({ stage: "paper" }); setPeople(false); setSize(1); } },
    snug: () => {
      if (busy || !hand) { job.remind(); return; }
      setHand(false);
      const heights = { ...state.heights, [lane]: Math.round(at.z * 10) / 10 };
      patch(mine.every((id) => heights[id] !== undefined) ? { heights, stage: "result", result: judgeHeights(heights) } : { heights, stage: "go" });
    },
    heightAgain: () => { patch({ heights: {}, result: null, stage: "go" }); },
    keepHeight: () => { if (state.result?.pass) save({ heights: state.heights }); },
    setX: (x) => { if (!busy && state.stage === "go") setPickX(Math.round(Math.min(1160, Math.max(700, x)))); },
    /** 低速走過兩道的吸取點，再去第一個盒子。 */
    toPick: async () => {
      if (blocked.length) { job.remind(); return; }
      for (const id of mine) if (!(await move({ world: [lineX, lanes[id].center], height: OVER }))) return;
      patch({ stage: "bin" });
    },
    toBin: async () => { const got = await move({ world: [box.x, box.y], height: BIN_HEIGHT, zone: "bin" }); if (got) { arrived.current = performance.now(); patch({ stage: "over" }); setSize(5); } },
    keepBin: () => {
      if (busy || fresh()) return;
      const { x, y } = toWorld(devices.frames?.[arm] || drawnFrame(arm), at), bins = { ...state.bins, [bin]: { arm: [at.x, at.y], world: [x, y] } };
      patch({ bins, stage: PRODUCTS.every((id) => bins[id]) ? "result" : "bin" });
    },
    keepPlace: () => save({ pickX: lineX, bins: state.bins }),
    redo: onRedo,
    people: () => setPeople(!people), hand: () => setHand(!hand),
  };

  // ---- 3D ----
  const errors = Object.fromEntries((part === "points" ? state.result?.points || [] : Object.values(state.recs)).map((one) => [one.id, one.error]));
  const shown = crosses.map((one) => ({ ...one, key: `arm.${arm}.${kind}.${one.id}`, error: errors[one.id] ?? null,
    state: state.result ? (state.result.blame?.id === one.id ? "bad" : "ok") : state.recs[one.id] ? "ok" : one.id === target?.id ? "now" : "wait" }));
  const slant = arm === "right" && !box && ["aim", "paper"].includes(state.stage); // 斜著看：畫面上的上下左右也是斜的
  const aiming = state.stage === "aim" && target, side = arm === "right" ? 1 : -1;
  const look = !active ? null
    : aiming ? { box: [target.x - 46, target.x + 46, target.y - 34, target.y + 34, 0, 40], yaw: arm === "right" ? -62 : 24, pitch: 50 }
      : state.stage === "paper" && lane ? { box: [ARMS[arm].pickX - 40, ARMS[arm].pickX + 40, lanes[lane].center - 30, lanes[lane].center + 30, 0, 34], yaw: arm === "right" ? -62 : 24, pitch: 14 }
        : box ? { box: [box.x - 130, box.x + 130, box.y - 110, box.y + 110, 0, 190], yaw: side * 16, pitch: 60 } : null;
  const work = !active ? null : {
    zero: true, plumb: aiming || ["paper", "over"].includes(state.stage) ? arm : null,
    crosses: shown.map(({ key, x, y, state: tone }) => ({ id: key, x, y, state: tone, shift: devices.paper?.[key] })),
    reach: part === "place" && !box ? reach : null,
  };

  return {
    arm, part, quick, ready, busy, job, state, people, hand, size, setSize, crosses: shown, target, lane, mine, lanes, lineX, reach, blocked, bin, canBead,
    done, todo, at, actions, look, work, checked, plan,
    slant, finished: !quick && stepsDone(progress, "arm"),
    setArm: (id) => { if (busy || id === arm || !todo(id)) return; if (verdict) setChecked(plan.all); setPickedArm(id); }, // 換手臂前，核對完的先記住
    canAdd: state.extra < ARM_CROSSES[arm].fit.length - FIT_START,
    feel: source.test?.feel && state.stage === "paper" && lane ? source.test.feel(arm, lane) : null,
    limits: STANDARD.arm, view: arm === "right" ? "hand.right" : "hand.left",
    measuring: ["solve", "result"].includes(state.stage),
  };
}
