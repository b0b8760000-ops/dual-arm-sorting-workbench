// 第 3 關「鏡頭」：尺靠鐵邊定 Y＝0 → 量四道 → 三台各拍一張、直接在畫面上點十字、算誤差。
// quick＝沿用上次：每台只點一個十字核對。拍的照、點的點還沒存之前，重開或斷線就重來。
import { useEffect, useState } from "react";
import { CAMERA_IDS, camerasReady, isBusy } from "../data/contract.js";
import { edgeProblem, laneProblem, lanesOfLines, LINE_IDS } from "./measure.js";
import { frameOf } from "../scene/lens.js";
import { nextStep } from "./progress.js";
import { canSkip, onlyGood, quickPlan, skippedOf } from "./quick.js";
import { CAMERA_CROSSES, shiftCrosses } from "./targets.js";
import { EDGE, INNER } from "../scene/layout.js";
import { useJob } from "./use-job.js";

const NO_LINES = Object.fromEntries(LINE_IDS.map((id) => [id, null]));
const MOVED = 4; // 重拍後十字差超過幾像素，就當成鏡頭或紙動過，那一點要重點

export function useCameraStage({ source, devices, progress, active, quick, onStep, onError, onQuick, onRedo, onRedoPart, onNeedConnection }) {
  const ready = devices.claimed && camerasReady(devices), busy = isBusy(devices);
  const job = useJob({ devices, ready, busy, onNeedConnection });
  const [against, setAgainst] = useState(null); // 尺頂住鐵邊沒有；還沒按過就照上次
  const [typed, setEdge] = useState(null), [lines, setLines] = useState(NO_LINES);
  const [pickedLine, pickLine] = useState(null);
  const [shot, setShot] = useState(null), [marks, setMarks] = useState({}); // { 1: { pixel, found } }
  const [picked, setPicked] = useState(null); // 正要點、或正在微調的十字
  const [result, setResult] = useState(null);
  const [working, setWorking] = useState(null); // photo | solve
  const [asking, setAsking] = useState(false); // 按了略過，等人確認
  const [checked, setChecked] = useState({}); // 快速核對：{ main: { pass, error } }；沒過的也記住

  const row = progress.stages.camera, saved = quick ? row.last?.data : row.data;
  const step = quick ? quickPlan(CAMERA_IDS, checked).next : nextStep(progress, "camera")?.id || null;
  const isCamera = CAMERA_IDS.includes(step), camera = isCamera ? step : null;
  // 輸送帶的尺寸：正在改的 → 這一關存過的 → 上次的 → 預設
  const kept = (row.data || row.last?.data)?.edge || null;
  const edge = typed || (kept ? { near: kept.near, far: kept.far, total: kept.total ?? kept.far + EDGE.total - EDGE.far } : EDGE);
  const ruler = against ?? kept?.from !== "belt", zero = ruler ? INNER : edge.near ?? INNER;
  const set = camera && shiftCrosses(CAMERA_CROSSES[camera], saved?.edge?.near);
  const crosses = !set ? [] : quick ? [{ ...set.check[0], kind: "check" }] : [...set.fit.map((one) => ({ ...one, kind: "fit" })), ...set.check.map((one) => ({ ...one, kind: "check" }))];
  const missing = crosses.find((one) => !marks[one.id]) || null, lost = crosses.find((one) => marks[one.id] && !marks[one.id].found) || null;
  const now = shot && !result ? picked || lost?.id || missing?.id || null : null;

  const plan = quick ? quickPlan(CAMERA_IDS, checked, camera, result && { pass: result.pass, error: result.checks[0].error }) : null;

  const clearShot = () => { setShot(null); setMarks({}); setPicked(null); setResult(null); setWorking(null); setAsking(false); job.setNote(null); };
  useEffect(clearShot, [step, active, devices.turns?.[camera]]); // 方向改了，舊的照片和點都不能用
  useEffect(() => { if (!ready && !busy) { clearShot(); setChecked({}); } }, [ready, busy]);
  useEffect(() => { clearShot(); setChecked({}); }, [progress.group, quick]); // 換了一組：別組核對過的不算
  useEffect(() => { if (!active) { setAgainst(null); setChecked({}); setEdge(null); setLines(NO_LINES); pickLine(null); } }, [active]);

  const list = (kind) => crosses.filter((one) => one.kind === kind).map(({ id, x, y }) => ({ id, pixel: marks[id].pixel, world: [x, y] }));
  /** 拍一張。keep：想留下的舊標點，每一個都在新照片上重新找過，找不到或動了就清掉。 */
  const photo = async (keep = marks) => {
    setWorking("photo");
    const got = await job.act(() => source.freezeCamera({ camera })), still = {};
    if (got) {
      for (const [id, one] of Object.entries(keep)) {
        const again = one.found && !one.hand && await job.act(() => source.refinePoint({ camera, shot: got.shot.id, pixel: one.pixel }));
        if (again && again.found && Math.hypot(again.pixel[0] - one.pixel[0], again.pixel[1] - one.pixel[1]) <= MOVED) still[id] = { pixel: again.pixel, found: true };
      }
      setMarks(still); setPicked(null); setShot(got.shot); setResult(null);
    }
    setWorking(null);
    return got;
  };
  const skippable = quick && isCamera && !shot && !working && !result && canSkip(row, camera);
  const actions = {
    askSkip: (on) => setAsking(on && skippable),
    /** 略過這一台：先當成沿用，記下沒核對過。最後一台略過時還有沒過的，回去再核對那一台。 */
    skip: () => {
      if (!skippable) return;
      const seen = { ...checked, [camera]: { pass: true, skipped: true, error: null } }, all = quickPlan(CAMERA_IDS, seen);
      setAsking(false);
      if (all.good.length === CAMERA_IDS.length) { setChecked(seen); onQuick(skippedOf(seen)); } else setChecked(all.next ? seen : onlyGood(seen));
    },
    photo: () => photo(),
    /** 在畫面上點了一下。 */
    mark: async (pixel) => {
      if (!now) return;
      const id = now;
      const got = await job.act(() => source.refinePoint({ camera, shot: shot.id, pixel }));
      if (!got) return;
      setMarks((old) => ({ ...old, [id]: { pixel: got.pixel, found: got.found } }));
      setPicked(got.found ? null : id); // 附近沒有十字：留在這一點，再點一次或用方向鍵移
    },
    pick: (id) => { if (shot && !result && !working) setPicked(id); },
    /** 方向鍵微調，單位是畫面的像素。 */
    nudge: (dx, dy) => { const id = picked; if (id && marks[id]) setMarks((old) => ({ ...old, [id]: { found: true, hand: true, pixel: [old[id].pixel[0] + dx, old[id].pixel[1] + dy] } })); },
    solve: async () => {
      if (missing || lost) { job.remind(); return; }
      setPicked(null); setWorking("solve");
      const got = await job.act(() => (quick
        ? source.checkCamera({ camera, shot: shot.id, calibration: saved?.[camera]?.model || null, point: list("check")[0] })
        : source.solveCamera({ camera, shot: shot.id, points: list("fit"), checks: list("check") })));
      setWorking(null);
      const worst = got && (quick ? got.result.error : got.result.checks?.length ? Math.max(...got.result.checks.map((one) => one.error)) : null);
      if (Number.isFinite(worst)) onError(camera, worst);
      if (got) setResult(quick ? { ...got.result, points: [], checks: [{ id: "A", error: got.result.error }], blame: got.result.pass ? null : { kind: "camera", id: camera, error: got.result.error } } : got.result);
    },
    /** 沒過：只重來最可能錯的那一點。紙可能動過，所以要重拍。 */
    again: async () => {
      if (quick && result.pass) { setChecked(onlyGood(plan.all)); return; } // 這一台過了：回去再核對沒過的
      const { [result.blame?.id]: gone, ...rest } = marks;
      await photo(quick || !gone ? {} : rest);
    },
    keep: () => {
      if (!result?.pass) return;
      if (!quick) { const { model, points, checks, limit } = result; onStep(camera, { [camera]: { model, points, checks, limit } }); return; }
      setChecked(plan.all);
      if (plan.good.length === CAMERA_IDS.length) onQuick(skippedOf(plan.all));
    },
    /** 這一台沒過，先記住，去核對下一台。 */
    later: () => setChecked(plan.all),
    redoPart: () => onRedoPart(plan.good, skippedOf(plan.all)),
    redo: onRedo,
    edge: (id, value) => setEdge({ ...edge, [id]: value }),
    /** 直接打數字（從鐵邊內側量的）。沒頂住時改綠帶的位置，綠帶寬不變。 */
    size: (id, typedValue) => {
      if (id === "wide") { setEdge({ ...edge, far: typedValue === null || edge.near === null ? null : edge.near + typedValue }); return; }
      const value = typedValue === null ? null : typedValue + INNER;
      setEdge(id === "near" && !ruler && value !== null && edge.near !== null && edge.far !== null ? { ...edge, near: value, far: edge.far + value - edge.near } : { ...edge, [id]: value });
    },
    line: (id, value) => setLines((old) => ({ ...old, [id]: value })),
    pickLine, ruler: () => setAgainst(!ruler),
    keepEdge: () => {
      if ([edge.near, edge.far, edge.total].includes(null) || edgeProblem(edge)) { job.remind(); return; }
      onStep("edge", { edge: { ...edge, from: ruler ? "rail" : "belt", zero: "inner" } });
      setEdge(null);
    },
    keepLanes: () => {
      if (LINE_IDS.some((id) => lines[id] === null) || laneProblem(lines, saved?.edge)) { job.remind(); return; }
      onStep("lanes", { lanes: lanesOfLines(lines) });
    },
  };

  // ---- 3D：紙要貼在哪、尺放哪、線量到哪 ----
  const errors = Object.fromEntries([...(result?.points || []), ...(result?.checks || [])].map((one) => [one.id, one.error]));
  const stateOf = (id) => (result ? (result.pass || (result.blame?.id !== id && result.blame?.kind !== "camera") ? "ok" : "bad") : id === now ? "now" : marks[id] ? "ok" : "wait");
  const shown = crosses.map((one) => ({ ...one, key: `camera.${camera}.${one.id}`, state: stateOf(one.id), mark: marks[one.id] || null, error: errors[one.id] ?? null }));
  const work = !active ? null : isCamera
    ? { zero: true, crosses: shown.map(({ key, x, y, state }) => ({ id: key, x, y, state, shift: devices.paper?.[key] })) }
    : { zero: true, ruler: { at: zero, to: Math.max(edge.far ?? 0, edge.total ?? 0) || EDGE.total }, lines: step === "edge" ? [edge.near, edge.far] : LINE_IDS.map((id) => lines[id]) };

  return {
    step, camera, quick, ready, busy, job, working, shot, frame: shot?.size || frameOf(camera, devices.turns), crosses: shown, now, missing, lost, result, picked, checked, plan, skippable, asking: asking && skippable,
    count: crosses.length - crosses.filter((one) => !marks[one.id]).length,
    ruler, zero, edge, lines, pickedLine,
    edgeProblem: edgeProblem(edge), laneProblem: step === "lanes" && saved?.edge ? laneProblem(lines, saved.edge) : null,
    actions, work, view: isCamera ? (camera === "main" ? "vision" : "lens") : "ruler",
    measuring: working === "solve" || Boolean(result),
  };
}
