// 第 3～6 關：算式、合格標準、假資料的失敗、存檔規則。
import test from "node:test";
import assert from "node:assert/strict";
import { tipOf } from "../src/arm/kinematics.js";
import { planDown, robotToWorld, worldToRobot } from "../src/arm/rules.js";
import { createFakeSource } from "../src/data/fake-source.js";
import { edgeProblem, fitArm, fitCamera, goodRuns, judgeArm, judgeArmCheck, judgeCamera, judgeHeights, judgeVerdict, laneProblem, lanesOfLines, pixelToWorld, STANDARD, worldToArm } from "../src/flow/measure.js";
import { activeGroup, emptyProgress, nextStep, progressReducer as step, restoreProgress, stepsDone } from "../src/flow/progress.js";
import { STEPS } from "../src/flow/steps.js";
import { ARM_CROSSES, CAMERA_CROSSES, LANE_IDS, lanesFrom, lanesOfArm, PRODUCTS, shiftCrosses, TRIALS } from "../src/flow/targets.js";
import { BINS, EDGE, LANES } from "../src/scene/layout.js";
import { frameOf, project } from "../src/scene/lens.js";

const pass = (p, id, more) => step(p, { type: "pass", id, result: "ok", at: 1, session: "s1", ...more });
const upTo = (...ids) => ids.reduce((p, id) => pass(p, id), emptyProgress());
const CAMERAS = ["main", "left", "right"], ARMS = ["left", "right"];
const seen = (camera, { id, x, y }, shift = [0, 0]) => ({ id, world: [x, y], pixel: project(camera, [x + shift[0], y + shift[1], 0]) });
const touched = (arm, { id, x, y }, shift = [0, 0]) => { const at = worldToRobot(arm, { x: x + shift[0], y: y + shift[1], z: 0 }); return { id, world: [x, y], arm: [at.x, at.y] }; };
async function ready() {
  const source = createFakeSource({ storage: { getItem: () => null, setItem() {} }, wait: () => Promise.resolve() });
  await source.load();
  source.test.connected();
  return source;
}

test("鏡頭：十字都在畫面裡；換算回來和皮帶上的位置一樣", () => {
  for (const camera of CAMERAS) {
    const { fit, check } = CAMERA_CROSSES[camera];
    for (const one of [...fit, ...check]) {
      const [u, v] = seen(camera, one).pixel;
      assert.ok(u > 10 && u < frameOf(camera)[0] - 10 && v > 10 && v < frameOf(camera)[1] - 10, `${camera} ${one.id}`);
    }
    const model = fitCamera(fit.map((one) => seen(camera, one)));
    for (const one of check) { const [x, y] = pixelToWorld(model, seen(camera, one).pixel); assert.ok(Math.hypot(x - one.x, y - one.y) < 0.01); }
  }
});

test("鏡頭：合格看沒參與計算的核對點；歪掉的紙會說是哪一點，而且不能過", () => {
  for (const camera of CAMERAS) {
    const { fit, check } = CAMERA_CROSSES[camera], checks = check.map((one) => seen(camera, one));
    assert.equal(judgeCamera(camera, fit.map((one) => seen(camera, one)), checks).pass, true);
    const shift = camera === "main" ? [7, 6] : [16, 14];
    const bad = judgeCamera(camera, fit.map((one) => seen(camera, one, one.id === "4" ? shift : undefined)), checks);
    assert.equal(bad.pass, false);
    assert.deepEqual([bad.blame.kind, bad.blame.id], ["point", "4"]);
    // 圖上最高的就是被怪的那一點，數字和文字一樣
    assert.equal(bad.points.find((one) => one.id === "4").error, bad.blame.error);
    assert.ok(bad.points.filter((one) => one.id !== "4").every((one) => one.error < bad.blame.error));
    const wrong = judgeCamera(camera, fit.map((one) => seen(camera, one)), check.map((one) => seen(camera, one, one.id === "B" ? [9, 9] : undefined)));
    assert.deepEqual([wrong.pass, wrong.blame.kind, wrong.blame.id], [false, "check", "B"]);
  }
  assert.equal(judgeCamera("main", [], []).pass, false);
});

test("鐵邊：0 靠錯邊、尺沒頂到、綠帶太窄都不能記", () => {
  assert.equal(edgeProblem({ near: 60, far: 360 }), null);
  assert.equal(edgeProblem({ near: 48, far: 348 }).code, "wrong-edge");
  assert.equal(edgeProblem({ near: 88, far: 388 }).code, "ruler-shift");
  assert.equal(edgeProblem({ near: 60, far: 150 }).code, "belt-narrow");
  assert.equal(edgeProblem({ near: null, far: null }), null);
  assert.equal(edgeProblem(EDGE), null);
  assert.equal(edgeProblem({ near: 50, far: 350, total: 340 }).code, "total-short");
  assert.equal(edgeProblem({ near: 50, far: 350, total: null }), null);
});

test("十字都貼在綠帶上；鐵邊寬不一樣時跟著移", () => {
  for (const near of [50, 62, 74.5]) for (const camera of CAMERAS) {
    const set = shiftCrosses(CAMERA_CROSSES[camera], near);
    for (const { y } of [...set.fit, ...set.check]) assert.ok(Number.isInteger(y) && y - 12 >= near && y + 12 <= near + 300, `${camera} ${near} ${y}`);
  }
  assert.equal(shiftCrosses(CAMERA_CROSSES.main, 62), CAMERA_CROSSES.main);
  assert.equal(shiftCrosses(CAMERA_CROSSES.main, undefined), CAMERA_CROSSES.main);
});

test("四道：從鐵邊往內是 4、3、2、1；太窄、超出綠帶、順序錯都說得出是哪一道", () => {
  const edge = { near: 30, far: 330 }, lines = { a: 30, b: 85, c: 140, d: 215, e: 270, f: 330 };
  assert.equal(laneProblem(lines, edge), null);
  assert.deepEqual(lanesOfLines(lines), { L4: [30, 85], L3: [85, 140], L2: [215, 270], L1: [270, 330] });
  assert.deepEqual(laneProblem({ ...lines, b: 60 }, edge), { code: "lane-narrow", lane: "L4", width: 30 });
  assert.equal(laneProblem({ ...lines, f: 340 }, edge).lane, "L1");
  assert.equal(laneProblem({ ...lines, d: 100 }, edge).code, "lane-order");
  assert.equal(lanesFrom({ lanes: { L4: [30, 80] } })[0].center, 55);
  assert.equal(lanesFrom(null).length, 4);
});

test("手臂：十字、核對點、兩道、盒子都搆得到", () => {
  for (const arm of ARMS) {
    for (const { x, y } of [...ARM_CROSSES[arm].fit, ...ARM_CROSSES[arm].check]) { const at = worldToRobot(arm, { x, y, z: 0 }); assert.ok(planDown(arm, { ...at, z: 15 }, "belt").ok, `${arm} ${x},${y}`); }
    assert.equal(lanesOfArm(arm).length, 2);
  }
  for (const bin of BINS) { const at = worldToRobot(bin.arm, { x: bin.x, y: bin.y, z: 0 }); assert.ok(planDown(bin.arm, { ...at, z: 95 }, "bin").ok, bin.arm); }
});

test("手臂：每一點差 2 mm 內才過；哪一張紙歪了抓得出來", () => {
  for (const arm of ARMS) {
    const five = ARM_CROSSES[arm].fit.slice(0, 5), good = five.map((one) => touched(arm, one));
    assert.equal(judgeArm(good).pass, true);
    const model = fitArm(good), one = ARM_CROSSES[arm].check[0], at = worldToRobot(arm, { x: one.x, y: one.y, z: 0 });
    assert.ok(Math.hypot(...worldToArm(model, [one.x, one.y]).map((value, k) => value - [at.x, at.y][k])) < 0.01);
    for (const id of ["1", "3", "5"]) {
      const bad = judgeArm(five.map((cross) => touched(arm, cross, cross.id === id ? [6, 5] : undefined)));
      assert.deepEqual([bad.pass, bad.blame.id], [false, id], `${arm} ${id}`);
      assert.ok(Math.abs(bad.points.find((row) => row.id === id).error - bad.blame.error) < 1e-9);
    }
  }
  assert.equal(judgeArm([]).pass, false);
  assert.equal(judgeArmCheck([{ id: "A", error: 2.9 }, { id: "B", error: 1 }]).pass, true);
  assert.equal(judgeArmCheck([{ id: "A", error: 1 }, { id: "B", error: 3.1 }]).blame.id, "B");
  assert.equal(judgeHeights({ L4: 0, L3: 4 }).pass, true);
  assert.equal(judgeHeights({ L4: 0, L3: 4.5 }).pass, false);
});

test("靜態夾取：沒吸到、沒進盒、試做的都不算；辨識沒看清楚和判錯分開", () => {
  const ok = { sucked: true, placed: true }, runs = { "L4.tape": [ok, { sucked: false, placed: false }, { sucked: true, placed: false }, { ...ok, trial: true }] };
  assert.equal(goodRuns(runs, "L4.tape", true), 1);
  assert.equal(goodRuns(runs, "L4.tape", false), 2);
  assert.equal(goodRuns(undefined, "L4.tape", true), 0);
  assert.deepEqual([judgeVerdict({ bad: false }, "good"), judgeVerdict({ bad: true }, "good"), judgeVerdict({ bad: false }, "defect"), judgeVerdict({ bad: true }, "unknown")], ["right", "wrong", "wrong", "again"]);
  for (const list of Object.values(TRIALS)) { assert.deepEqual(list.map((one) => one.lane), LANE_IDS); assert.deepEqual(new Set(list.map((one) => one.product)), new Set(PRODUCTS)); }
});

test("假資料：拍照看不到十字、紙歪了，重拍就好", async () => {
  const source = await ready();
  source.test.toggleFault("photo.main");
  assert.equal((await source.freezeCamera({ camera: "main" })).failures[0].code, "no-cross");
  source.test.toggleFault("paper.main");
  const solve = async () => {
    const { shot } = await source.freezeCamera({ camera: "main" }), { fit, check } = CAMERA_CROSSES.main;
    const mark = async ({ id, x, y }) => { const [dx, dy] = source.getState().paper[`camera.main.${id}`] || [0, 0]; const got = await source.refinePoint({ camera: "main", shot: shot.id, pixel: project("main", [x + dx + 1, y + dy, 0]) }); assert.equal(got.found, true); return { id, world: [x, y], pixel: got.pixel }; };
    return (await source.solveCamera({ camera: "main", points: await Promise.all(fit.map(mark)), checks: await Promise.all(check.map(mark)) })).result;
  };
  const bad = await solve();
  assert.deepEqual([bad.pass, bad.blame.id], [false, "4"]);
  assert.equal((await solve()).pass, true);
  const { shot } = await source.freezeCamera({ camera: "main" });
  assert.equal((await source.refinePoint({ camera: "main", shot: shot.id, pixel: [640, 20] })).found, false);
  source.test.toggleFault("bump.left");
  const one = CAMERA_CROSSES.left.check[0], point = { id: "A", world: [one.x, one.y], pixel: project("left", [one.x, one.y, 0]) };
  assert.equal((await source.checkCamera({ camera: "left", calibration: null, point })).result.pass, false);
  assert.equal((await source.checkCamera({ camera: "left", calibration: null, point })).result.pass, true);
});

test("假資料：手臂沒確認就不動；走到十字附近；再往下會壓到皮帶就擋住", async () => {
  const source = await ready(), one = ARM_CROSSES.right.fit[0], at = { arm: "right", world: [one.x, one.y], height: 15, points: null, cross: "fit.1", speed: 20 };
  const before = source.getState().arms.right.pose;
  assert.equal((await source.goWorld({ ...at, confirmed: false })).failures[0].code, "not-confirmed");
  assert.equal(source.getState().arms.right.pose, before);
  assert.equal((await source.goWorld({ ...at, confirmed: true })).ok, true);
  const spot = robotToWorld("right", tipOf(source.getState().arms.right.pose));
  assert.ok(Math.hypot(spot.x - one.x, spot.y - one.y) < 15);
  await source.goWorld({ arm: "right", world: [840, 77], height: 10, points: null, saved: true, lane: "L4", speed: 20, confirmed: true });
  let last;
  for (let i = 0; i < 40; i += 1) { last = await source.jog({ arm: "right", dir: "-Z", step: 1, speed: 20, confirmed: true, zone: "belt" }); if (!last.ok) break; }
  assert.equal(last.failures[0].code, "touching");
  assert.equal((await source.goWorld({ ...at, world: [100, 100], confirmed: true })).ok, false);
});

test("假資料：四道 × 兩種都夾得進盒；找不到、沒吸到、掉半路看得出來", async () => {
  const source = await ready();
  for (const { id: lane, arm } of LANES) for (const product of PRODUCTS) {
    const { item } = await source.findItem({ arm, lane, product });
    assert.equal((await source.pickOnce({ arm, item, speed: 20, confirmed: false })).failures[0].code, "not-confirmed");
    assert.equal((await source.pickOnce({ arm, item, speed: 20, confirmed: true })).ok, true, `${lane} ${product}`);
    assert.equal(source.getState().item.at, "bin");
  }
  source.test.toggleFault("find");
  assert.equal((await source.findItem({ arm: "right", lane: "L4", product: "tape" })).failures[0].code, "not-found");
  for (const [fault, where] of [["miss", "belt"], ["drop", "floor"]]) {
    source.test.toggleFault(fault);
    const { item } = await source.findItem({ arm: "right", lane: "L4", product: "tape" });
    assert.equal((await source.pickOnce({ arm: "right", item, speed: 20, confirmed: true })).ok, true); // 沒有感測器：動作做完就是 ok
    assert.equal(source.getState().item.at, where);
  }
});

test("假資料：模型打不開、少類別不能用；判錯和沒看清楚各發生一次", async () => {
  const source = await ready(), models = await source.listModels();
  const full = models.find((one) => one.now), short = models.find((one) => !one.classes.includes("defect"));
  assert.deepEqual((await source.useModel({ id: short.id })).failures[0].missing, ["defect"]);
  source.test.toggleFault("model");
  assert.equal((await source.useModel({ id: full.id })).failures[0].code, "model-broken");
  assert.equal((await source.useModel({ id: full.id })).ok, true);
  const expect = { product: "tape", bad: false, lane: "L4" };
  source.test.toggleFault("wrong"); assert.equal((await source.judgeNext({ expect, model: full.id })).verdict, "defect");
  source.test.toggleFault("blur"); assert.equal((await source.judgeNext({ expect, model: full.id })).verdict, "unknown");
  assert.equal((await source.judgeNext({ expect, model: full.id })).verdict, "good");
});

test("假資料：做到一半斷線，那個動作作廢，手臂要重新回原點", async () => {
  const waits = [];
  const source = createFakeSource({ storage: { getItem: () => null, setItem() {} }, wait: () => new Promise((done) => waits.push(done)) });
  source.load(); source.test.connected();
  const job = source.goWorld({ arm: "left", world: [980, 250], height: 15, points: null, speed: 20, confirmed: true });
  source.test.drop("left");
  waits.forEach((done) => done());
  assert.equal((await job).cancelled, true);
  assert.equal(source.getState().arms.left.home, "no");
});

test("存檔：每夾一次就存；沒過的步驟可以退回；重做不動驗證過的那組", () => {
  let p = upTo("connect", "manual", "camera", "arm");
  p = step(p, { type: "note", id: "static", data: { runs: { "L4.tape": [{ sucked: true, placed: true }] } } });
  p = restoreProgress(JSON.parse(JSON.stringify(p)));
  assert.equal(p.stages.static.data.runs["L4.tape"].length, 1);
  assert.equal(p.stages.static.status, "todo");
  assert.equal(step(p, { type: "note", id: "arm", data: { x: 1 } }), p); // 已經通過的不改

  let q = upTo("connect", "manual", "camera");
  for (const id of ["right.points", "right.check"]) q = step(q, { type: "step", id: "arm", step: id, data: { right: { [id]: 1 } } });
  q = step(q, { type: "undo", id: "arm", steps: ["right.points", "right.check"] });
  assert.equal(nextStep(q, "arm").id, "right.points");
  for (const one of STEPS.arm) q = step(q, { type: "step", id: "arm", step: one.id });
  assert.equal(stepsDone(q, "arm"), true);

  let r = upTo("connect", "manual", "camera", "arm", "static", "vision", "timing", "dynamic");
  const kept = r.group;
  r = step(r, { type: "redo", id: "camera" });
  assert.notEqual(r.group, kept);
  assert.equal(activeGroup(r).origin, "rail");
  for (const id of ["arm", "static", "vision", "timing", "dynamic"]) assert.equal(r.stages[id].status, "recheck");
  assert.equal(r.groups.find((one) => one.id === kept).stages.camera.status, "passed");
});

test("舊存檔：示意時代標過的第 3～6 關不算數，第 1、2 關與原本那組留著", () => {
  const old = JSON.parse(JSON.stringify({ ...upTo("connect", "manual", "camera", "arm", "static", "vision"), version: 2 }));
  const p = restoreProgress(old);
  assert.equal(p.stages.manual.status, "passed");
  for (const id of ["camera", "arm", "static", "vision"]) assert.equal(p.stages[id].status, "todo", id);
});

test("重做任何一關，做完都標得了通過：只會讓後面的關變黃", () => {
  const all = ["connect", "manual", "camera", "arm", "static", "vision", "timing", "dynamic"];
  for (const id of all) {
    const p = pass(step(upTo(...all), { type: "redo", id }), id);
    assert.equal(p.stages[id].status, "passed", id);
    for (const before of all.slice(0, all.indexOf(id))) assert.equal(p.stages[before].status, "passed", `${id} 動到 ${before}`);
  }
});

test("合格標準只有一份，是規劃的建議值", () => {
  assert.deepEqual(STANDARD, { camera: { main: 1, left: 3, right: 3 }, arm: { fit: 2, check: 3 }, height: 4, lane: 40, picks: 1, timing: { belt: 3, distance: 1000, trials: 5, spread: 0.03, arm: 0.1 }, streak: 10 });
});
