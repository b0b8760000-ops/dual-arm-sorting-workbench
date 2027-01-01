// 載入測過的：只換還沒過的關、一律要核對；核對沒過只重做那幾個；標記 { source: "original" } 到哪都不當機。
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { activeGroup, armReady, uncheckedCameras, canReuse, emptyProgress, errorsOf, firstOpen, loadable, loadUpTo, showUnlocked, untouched, missingBefore, nextStep, progressReducer as step, restoreProgress, stepMark, stepsDone, worldDirections } from "../src/flow/progress.js";
import { fitArm } from "../src/flow/measure.js";
import { canSkip, onlyGood, quickPlan, skippedOf } from "../src/flow/quick.js";
import { KNOWN_LEAD, KNOWN_TIMING } from "../src/flow/steps.js";
import { lanesFrom } from "../src/flow/targets.js";
import { settingsOf } from "../src/flow/use-dynamic.js";
import { createFakeSource } from "../src/data/fake-source.js";

const USUAL = { near: 62, far: 362, total: 374, from: "rail", zero: "inner" };
const MARK = { source: "original" }, IDS = ["manual", "camera", "arm", "vision", "timing"];
const EDGE = { near: 58, far: 358, total: 370, from: "rail", zero: "inner" }, LANES = { L4: [48, 115], L3: [115, 173], L2: [235, 293], L1: [293, 348] };
const pass = (p, id, more) => step(p, { type: "pass", id, result: "ok", at: 1, session: "s1", ...more });
const reuse = (p, id) => step(p, { type: "pass", id, mode: "reuse" });
const upTo = (...ids) => ids.reduce((p, id) => pass(p, id), emptyProgress());
const load = (p, from = "original") => step(p, { type: "load", from });
const plain = (p) => JSON.parse(JSON.stringify(p)), again = (p) => restoreProgress(plain(p));
const loaded = () => load(upTo("connect"));

test("載入原本：五關變成要核對，鏡頭與手臂只放標記；靜態、動態不載入", () => {
  const p = loaded();
  for (const id of IDS) { assert.equal(p.stages[id].status, "recheck", id); assert.equal(p.stages[id].data, null); assert.deepEqual(p.stages[id].steps, {}); assert.equal(p.stages[id].last.result, "原本"); assert.equal(canReuse(p, id), true); }
  assert.deepEqual(p.stages.camera.last.data, { edge: USUAL, main: MARK, left: MARK, right: MARK }, "鐵邊寬寫死在這一組");
  assert.deepEqual(p.stages.arm.last.data, { right: MARK, left: MARK });
  assert.deepEqual(p.stages.timing.last.data, KNOWN_TIMING);
  assert.equal(p.stages.vision.last.data, null);
  for (const id of ["static", "dynamic"]) assert.deepEqual([p.stages[id].status, p.stages[id].last], ["todo", null], id);
  assert.equal(activeGroup(p).from, "original");
  assert.equal(activeGroup(p).verified, false);
  assert.deepEqual(missingBefore(p, "dynamic"), IDS, "載入不等於通過");
});

test("載入：已經通過的不動，只換還沒過的", () => {
  const before = upTo("connect", "manual"), p = load(before);
  assert.deepEqual(loadable(before, "original"), [...IDS.slice(1), "dynamic"]);
  assert.equal(p.stages.dynamic.last, null, "沒選展示頁就不帶提前量");
  assert.equal(p.stages.manual, before.stages.manual);
  assert.equal(p.stages.connect, before.stages.connect);
  assert.equal(p.stages.camera.status, "recheck");
  assert.deepEqual(p.groups[0], before.groups[0], "原本那組不變");
});

test("載入：這一組量過的鐵邊留著，做到一半的步驟、誤差清掉", () => {
  let p = upTo("connect", "manual");
  p = step(p, { type: "step", id: "camera", step: "edge", data: { edge: EDGE } });
  p = step(p, { type: "step", id: "camera", step: "lanes", data: { lanes: LANES } });
  p = step(p, { type: "error", id: "camera", key: "main", error: 9 });
  p = load(p);
  assert.deepEqual(p.stages.camera.last.data, { edge: EDGE, main: MARK, left: MARK, right: MARK });
  assert.equal(p.stages.camera.errors, undefined);
  assert.equal(nextStep(p, "camera").id, "edge");
  p = load(p); // 再載入一次：鐵邊這時在 last
  assert.deepEqual(p.stages.camera.last.data.edge, EDGE);
});

test("載入：目前是原本、驗證過、來源是自己、沒有這一組，都不作用", () => {
  const p = upTo("connect");
  for (const from of ["new-1", "new-9", null]) assert.equal(load(p, from), p);
  const original = step(p, { type: "use-group", id: "original" });
  assert.equal(load(original, "new-1"), original);
  const done = upTo("connect", ...IDS, "dynamic");
  assert.equal(activeGroup(done).verified, true);
  assert.equal(load(done), done);
  const redone = step(done, { type: "redo", id: "camera" }), wired = { ...redone, groups: redone.groups.map((one) => ({ ...one, verified: true })) };
  assert.equal(load(wired), wired);
});

test("載入別的一組：照抄它上次的結果；已經有來源的不改來源", () => {
  const camera = { edge: EDGE, lanes: LANES, main: { model: { h: [1] }, checks: [{ id: "A", error: 0.4 }] }, left: { model: { h: [2] }, checks: [] }, right: MARK };
  let p = pass(upTo("connect", "manual"), "camera", { data: camera });
  p = step(p, { type: "new-group" });
  assert.equal(activeGroup(p).from, null);
  assert.deepEqual(loadable(p, "new-1"), ["manual", "camera"]);
  p = load(p, "new-1");
  assert.deepEqual(p.stages.camera.last, { result: "新的 1", loaded: true, at: 1, data: camera });
  assert.equal(activeGroup(p).from, "new-1");
  assert.equal(p.stages.arm.last, null, "來源沒有的關不動");
  p = load(p, "original");
  assert.equal(activeGroup(p).from, "new-1");
  assert.deepEqual(p.stages.camera.last.data, { edge: EDGE, main: MARK, left: MARK, right: MARK });
});

test("載入：靠舊數字做的靜態、動態要重驗", () => {
  let p = upTo("connect", ...IDS.slice(0, 3), "static");
  p = step(p, { type: "redo", id: "camera" });
  p = { ...p, stages: { ...p.stages, static: { ...p.stages.static, status: "passed" }, dynamic: { status: "passed", last: { data: { lead: { right: 1, left: 1 } } }, steps: { look: "done" }, data: null } } };
  p = load(p);
  assert.equal(p.stages.static.status, "recheck");
  assert.deepEqual([p.stages.dynamic.status, p.stages.dynamic.steps], ["recheck", {}]);
});

test("載入後存檔再讀回來不變；沿用核對過就通過", () => {
  let p = loaded();
  assert.deepEqual(again(p), plain(p));
  for (const id of IDS) { p = reuse(p, id); assert.equal(p.stages[id].status, "passed", id); assert.deepEqual(p.stages[id].data, p.stages[id].last.data); }
  assert.deepEqual(missingBefore(p, "dynamic"), []);
  assert.equal(canReuse(p, "dynamic"), false, "提前量要重量");
  assert.equal(worldDirections(p, "right") !== null, true);
  assert.deepEqual(again(p), plain(p));
});

test("只重做右臂：左臂留著算做完，下游變黃，讀回來不變", () => {
  let p = reuse(reuse(loaded(), "manual"), "camera");
  p = step(step(p, { type: "error", id: "arm", key: "right", error: 8 }), { type: "error", id: "arm", key: "left", error: 1 });
  p = pass(pass({ ...p, stages: { ...p.stages, arm: { ...p.stages.arm, status: "passed" } } }, "vision"), "timing");
  p = { ...p, stages: { ...p.stages, arm: { ...p.stages.arm, status: "recheck" } } };
  p = step(p, { type: "redo-part", id: "arm", keep: ["left"] });
  const { arm } = p.stages;
  assert.equal(arm.status, "todo");
  assert.deepEqual(arm.data, { left: MARK });
  assert.deepEqual(arm.errors, { left: 1 });
  assert.deepEqual(Object.keys(arm.steps), ["left.points", "left.check", "left.height", "left.place"]);
  assert.deepEqual(arm.last.data, { right: MARK, left: MARK }, "上次的留著");
  assert.equal(nextStep(p, "arm").id, "right.points");
  assert.deepEqual([armReady(p, "left"), armReady(p, "right")], [true, false]);
  assert.equal(p.stages.timing.status, "recheck");
  assert.equal(p.stages.vision.status, "passed", "手臂不影響辨識");
  assert.deepEqual(again(p), plain(p));
  const points = [{ id: "1", world: [0, 0], arm: [0, 0] }];
  for (const part of ["points", "check", "height", "place"]) p = step(p, { type: "step", id: "arm", step: `right.${part}`, data: { right: { points } } });
  assert.equal(stepsDone(p, "arm"), true);
  assert.deepEqual(pass(p, "arm").stages.arm.last.data, { left: MARK, right: { points } });
});

test("只重做一台鏡頭：留著的不用再量，鐵邊與四道也不用", () => {
  const base = reuse(loaded(), "manual"), part = (p, keep) => step(p, { type: "redo-part", id: "camera", keep });
  let p = part(base, ["right", "main"]);
  assert.deepEqual(p.stages.camera.steps, { edge: "done", lanes: "done", main: "done", right: "done" });
  assert.deepEqual(p.stages.camera.data, { edge: USUAL, main: MARK, right: MARK });
  assert.equal(nextStep(p, "camera").id, "left");
  assert.equal(p.stages.arm.status, "recheck");
  assert.deepEqual(p.stages.arm.last.data, { right: MARK, left: MARK }, "下游載入的還在");
  const own = { ...base, stages: { ...base.stages, camera: { ...base.stages.camera, last: { ...base.stages.camera.last, data: { ...base.stages.camera.last.data, edge: EDGE, lanes: LANES } } } } };
  p = part(own, ["main", "right"]);
  assert.equal(nextStep(p, "camera").id, "left");
  assert.deepEqual(p.stages.camera.data, { edge: EDGE, lanes: LANES, main: MARK, right: MARK });
  p = part(own, []);
  assert.deepEqual(p.stages.camera.data, { edge: EDGE, lanes: LANES });
  assert.deepEqual(part(base, []).stages.camera.data, { edge: USUAL });
  assert.equal(nextStep(part(base, []), "camera").id, "lanes", "沒有留下鏡頭：四道要量");
});

test("只重做：通過的、全部都留、別的關，都不作用；驗證過的先另開一組", () => {
  const p = reuse(loaded(), "manual"), part = (q, id, keep) => step(q, { type: "redo-part", id, keep });
  assert.equal(part(p, "manual", ["left"]), p);
  assert.equal(part(p, "arm", ["left", "right"]), p);
  assert.equal(part(emptyProgress(), "arm", ["left"]).stages.arm.status, "todo");
  const passed = reuse(p, "camera");
  assert.equal(part(passed, "camera", ["main"]), passed);
  const original = step(upTo("connect"), { type: "use-group", id: "original" }), made = part(original, "camera", ["main"]);
  assert.equal(made.group, "new-2");
  assert.deepEqual([activeGroup(made).origin, activeGroup(made).from, activeGroup(made).verified], ["rail", "original", false]);
  assert.deepEqual(made.stages.camera.data, { edge: USUAL, main: MARK }, "原本那組沒有自己的數字，也用標記");
  assert.deepEqual(made.groups[0].stages.camera, original.stages.camera);
  const arm = part(original, "arm", ["left"]);
  assert.equal(activeGroup(arm).origin, "belt");
  assert.deepEqual(arm.stages.camera.last.data, { edge: USUAL, main: MARK, left: MARK, right: MARK }, "開新組時也寫死鐵邊");
});

test("標記丟進會讀數字的地方都不當機", async () => {
  const p = reuse(reuse(loaded(), "manual"), "camera");
  assert.deepEqual(errorsOf(p).map((one) => one.error), [null, null, null, null, null]);
  assert.deepEqual(lanesFrom(p.stages.camera.data), lanesFrom(null));
  const frames = { right: { lanes: [{ id: "L4", y: 80 }, { id: "L3", y: null }] } }, L4 = lanesFrom(p.stages.camera.data, frames).find((one) => one.id === "L4");
  assert.deepEqual([L4.center, (L4.y0 + L4.y1) / 2], [80, 80]);
  assert.deepEqual(lanesFrom({ lanes: LANES }, frames).find((one) => one.id === "L4").y0, 48, "自己量的優先");
  assert.equal(armReady(p, "right"), false);
  assert.equal(stepMark(p, "arm", "right.points"), undefined);
  assert.equal(Boolean(MARK.points && fitArm(MARK.points)), false);
  assert.equal(settingsOf(p).belt, KNOWN_TIMING.belt.speed);
  const undone = step({ ...p, stages: { ...p.stages, arm: { ...p.stages.arm, status: "todo", data: { left: MARK, right: { checks: [] } }, steps: { "right.points": "done" } } } }, { type: "undo", id: "arm", steps: ["right.points", "right.check"] });
  assert.deepEqual(undone.stages.arm.data, { left: MARK, right: {} });
  const source = createFakeSource({ storage: { getItem: () => null, setItem() {} }, wait: () => Promise.resolve() });
  await source.load(); source.test.connected();
  const went = await source.goWorld({ arm: "right", points: MARK.points || null, saved: true, world: [840, 115], height: 15, cross: "check.A", speed: 20, confirmed: true });
  assert.equal(went.ok, true);
  assert.equal((await source.checkCamera({ camera: "main", calibration: MARK.model || null, point: { id: "A", pixel: [600, 300], world: [265, 130] } })).ok, true);
});

test("快速核對：沒過的先記住，全部看完才說只重做哪幾個", () => {
  const ids = ["main", "left", "right"];
  let plan = quickPlan(ids, {}, "main", { pass: false, error: 9 });
  assert.deepEqual([plan.next, plan.good, plan.bad], ["left", [], ["main"]]);
  plan = quickPlan(ids, plan.all, "left", { pass: true, error: 1 });
  plan = quickPlan(ids, plan.all, "right", { pass: true, error: 1 });
  assert.deepEqual([plan.next, plan.good, plan.bad], [null, ["left", "right"], ["main"]]);
  assert.equal(quickPlan(ids, onlyGood(plan.all)).next, "main", "再核對：只重看沒過的那一台");
  assert.deepEqual(quickPlan(ids, onlyGood(plan.all), "main", { pass: true, error: 0.5 }).bad, []);
});

test("畫面規矩：載入的按鈕只在還沒開始的那一關，運轉或忙的時候載入不了", () => {
  const app = readFileSync(new URL("../src/App.jsx", import.meta.url), "utf8"), groups = readFileSync(new URL("../src/ui/Groups.jsx", import.meta.url), "utf8");
  assert.match(app, /else if \(!working\) \{\s+main = \{ label: BEGIN[^\n]+\n\s+if \(canLoad/);
  assert.match(app, /const load = \(from, picked, trust = false\) => \{\s+if \(busy \|\| running\) return;/);
  assert.match(groups, /\{!locked && <button[^\n]+setAsking\(true\)[^\n]+\n[^\n]+\n\s+\{!locked && <button[^\n]+onLoad\(chosen\.id, ids, false\)/);
});

test("鐵邊重量：載入的鏡頭留著，0 點是固定的", () => {
  const start = step(step(load(step(upTo("connect", "manual"), { type: "step", id: "camera", step: "edge", data: { edge: EDGE } })), { type: "error", id: "camera", key: "left", error: 9 }), { type: "redo-part", id: "camera", keep: ["main"] });
  assert.deepEqual(start.stages.camera.data.main, MARK);
  const same = step(start, { type: "step", id: "camera", step: "edge", data: { edge: { ...EDGE, total: 400 } } });
  assert.deepEqual(same.stages.camera.data.main, MARK);
  const other = step(start, { type: "step", id: "camera", step: "edge", data: { edge: { ...EDGE, near: 55 } } });
  assert.deepEqual(other.stages.camera.data.main, MARK);
  assert.deepEqual(start.stages.camera.data.main, MARK, "舊的不能被改到");
});

test("這一組沒量過鐵邊：載入時帶別組量過的", () => {
  const measured = step(upTo("connect", "manual"), { type: "step", id: "camera", step: "edge", data: { edge: EDGE } });
  assert.deepEqual(load(step(measured, { type: "new-group" })).stages.camera.last.data.edge, EDGE);
});

test("載入別組：這一組剛量的鐵邊不被蓋掉", () => {
  let p = step(upTo("connect", "manual"), { type: "step", id: "camera", step: "edge", data: { edge: EDGE } });
  p = pass(p, "camera", { data: { edge: EDGE, lanes: LANES, main: { model: 1 } } });
  p = step(step(p, { type: "new-group" }), { type: "step", id: "camera", step: "edge", data: { edge: USUAL } });
  p = load(p, "new-1");
  assert.deepEqual(p.stages.camera.last.data, { edge: USUAL, lanes: LANES, main: { model: 1 } });
});

test("進度不一樣：只載入選的關；自己量過、做到一半的預設不選，也不會被動到", () => {
  let p = step(upTo("connect", "manual", "camera", "arm"), { type: "redo", id: "camera" }); // 鏡頭重做中、手臂自己量過要重驗
  assert.deepEqual(IDS.filter((id) => untouched(p, id)), ["vision", "timing"]);
  p = step(p, { type: "step", id: "camera", step: "edge", data: { edge: EDGE } });
  const some = step(p, { type: "load", from: "original", ids: ["vision", "timing"] });
  assert.equal(some.stages.camera, p.stages.camera);
  assert.equal(some.stages.arm, p.stages.arm);
  assert.equal(some.stages.vision.last.result, "原本");
  const fresh = step(upTo("connect", "manual"), { type: "step", id: "camera", step: "edge", data: { edge: EDGE } });
  assert.equal(untouched(fresh, "camera"), true, "只量了鐵邊：可以載入");
  assert.equal(untouched(step(fresh, { type: "step", id: "camera", step: "lanes", data: { lanes: LANES } }), "camera"), false);
  assert.equal(step(p, { type: "load", from: "original", ids: [] }), p);
});

test("只載入前面的關：後面自己通過的要重驗，數字留著", () => {
  const p = pass(upTo("connect", "manual", "camera"), "arm", { data: { right: { pickX: 1 } } });
  const back = { ...p, stages: { ...p.stages, camera: { ...p.stages.camera, status: "recheck" } } };
  const got = step(back, { type: "load", from: "original", ids: ["camera"] });
  assert.equal(got.stages.arm.status, "recheck");
  assert.deepEqual(got.stages.arm.data, { right: { pickX: 1 } });
});

test("0 點改到鐵邊內側：舊存檔的鐵邊換過來，校正的數字一個都不動", () => {
  const p = load(upTo("connect", "manual")), data = { ...p.stages.camera.last.data, edge: { near: 50, far: 350 }, main: { model: { h: [1, 2] } } };
  const saved = { ...p, stages: { ...p.stages, camera: { ...p.stages.camera, last: { ...p.stages.camera.last, data } } } };
  const back = restoreProgress(JSON.parse(JSON.stringify(saved)));
  assert.deepEqual(back.stages.camera.last.data, { ...data, edge: USUAL });
  assert.deepEqual(JSON.parse(JSON.stringify(back.stages.arm)), JSON.parse(JSON.stringify(p.stages.arm)));
  assert.deepEqual(restoreProgress(JSON.parse(JSON.stringify(back))).stages.camera.last, back.stages.camera.last, "只換一次");
});

// ---- 載入的左、右鏡頭可以略過核對 ----
const atCamera = () => reuse(loaded(), "manual");
const skipTo = (p, unchecked) => step(p, { type: "pass", id: "camera", mode: "reuse", unchecked });

test("只有載入的左、右鏡頭能略過；主鏡頭、自己量的不行", () => {
  const { camera } = atCamera().stages;
  assert.deepEqual(["main", "left", "right"].map((id) => canSkip(camera, id)), [false, true, true]);
  const own = { edge: EDGE, lanes: LANES, main: { model: {} }, left: { model: {} }, right: { model: {} } };
  let p = pass(upTo("connect", "manual"), "camera", { data: own });
  p = { ...p, stages: { ...p.stages, camera: { ...p.stages.camera, status: "recheck" } } };
  assert.equal(canSkip(p.stages.camera, "left"), false, "自己量的要核對");
  p = load(step(p, { type: "new-group" }), "new-1");
  assert.equal(canSkip(p.stages.camera, "left"), true, "從別組載入的可以");
  assert.deepEqual(uncheckedCameras(skipTo(step(pass(upTo("connect", "manual"), "camera", { data: own }), { type: "wired", cameras: true }), ["left"])), [], "不是載入的，送了也不算");
});

test("略過：這一關通過、記下沒核對、數字不動；主鏡頭寫進去也不採用", () => {
  const p = skipTo(atCamera(), ["main", "left", "right"]);
  assert.equal(p.stages.camera.status, "passed");
  assert.deepEqual(uncheckedCameras(p), ["left", "right"]);
  assert.deepEqual(p.stages.camera.data, atCamera().stages.camera.last.data);
  assert.deepEqual(errorsOf(p).slice(0, 3).map((one) => one.tone), ["none", "skip", "skip"]);
  assert.deepEqual(again(p), plain(p), "存檔讀回來還在");
  assert.deepEqual(uncheckedCameras(skipTo(atCamera(), [])), []);
  assert.equal("unchecked" in reuse(atCamera(), "camera").stages.camera, false);
});

test("補核對：只有鏡頭變成要核對，後面通過的不動；核對完就清掉", () => {
  let p = skipTo(atCamera(), ["left", "right"]);
  for (const id of ["arm", "vision", "timing"]) p = reuse(p, id);
  p = step(p, { type: "verify" });
  assert.deepEqual(["camera", "arm", "vision", "timing"].map((id) => p.stages[id].status), ["recheck", "passed", "passed", "passed"]);
  p = skipTo(p, ["right"]);
  assert.deepEqual(uncheckedCameras(p), ["right"]);
  p = skipTo(step(p, { type: "verify" }), []);
  assert.deepEqual(uncheckedCameras(p), []);
  assert.equal(step(p, { type: "verify" }), p, "沒有略過的就不動");
});

test("主鏡頭沒過、左右略過：只重做主鏡頭，略過的還記著；重量過就不算", () => {
  let p = step(atCamera(), { type: "redo-part", id: "camera", keep: ["left", "right"], unchecked: ["left", "right"] });
  assert.equal(nextStep(p, "camera").id, "main");
  p = step(p, { type: "step", id: "camera", step: "main", data: { main: { model: {}, checks: [] } } });
  assert.equal(stepsDone(p, "camera"), true);
  assert.deepEqual(uncheckedCameras(pass(p, "camera")), ["left", "right"]);
  p = step(p, { type: "step", id: "camera", step: "left", data: { left: { model: {} } } });
  assert.deepEqual(uncheckedCameras(pass(p, "camera")), ["right"]);
  assert.equal("unchecked" in step(p, { type: "redo", id: "camera" }).stages.camera, false);
  assert.equal("unchecked" in load(step(p, { type: "redo", id: "camera" })).stages.camera, false);
});

test("快速核對的名單：略過的算過，另外記得是哪幾台", () => {
  const seen = { main: { pass: false, error: 9 }, left: { pass: true, skipped: true, error: null } };
  assert.deepEqual([quickPlan(["main", "left", "right"], seen).next, skippedOf(seen), Object.keys(onlyGood(seen))], ["right", ["left"], ["left"]]);
});

// ---- 載入到第幾關、不核對直接用 ----
const direct = (p, to = "dynamic", from = "original") => step(p, { type: "load", from, ids: loadUpTo(p, from, to), trust: true });

test("載入到第幾關：到哪一關就換哪幾關；中間有洞到不了", () => {
  const p = upTo("connect");
  assert.deepEqual(loadUpTo(p, "original", "arm"), ["manual", "camera", "arm"]);
  assert.deepEqual(loadUpTo(p, "original", "dynamic"), [...IDS, "dynamic"]);
  assert.deepEqual(loadUpTo(pass(p, "manual"), "original", "camera"), ["camera"], "通過的不動");
  const half = step(pass(p, "manual"), { type: "new-group" });
  assert.deepEqual([loadUpTo(half, "new-1", "manual"), loadUpTo(half, "new-1", "arm")], [["manual"], null]);
});

test("不核對，直接用到展示頁：每一關通過、標著沒核對、展示解鎖、數字和原本一樣", () => {
  const p = direct(upTo("connect"));
  for (const id of [...IDS, "dynamic"]) assert.deepEqual([p.stages[id].status, p.stages[id].trusted], ["passed", true], id);
  assert.equal(showUnlocked(p), true);
  assert.deepEqual(settingsOf(p), { belt: 24.46, lead: KNOWN_LEAD });
  assert.deepEqual(uncheckedCameras(p), ["main", "left", "right"], "靜態夾取前要補核對");
  assert.deepEqual(errorsOf(p).map((one) => one.tone), ["skip", "skip", "skip", "skip", "skip"]);
  assert.equal(activeGroup(p).verified, false, "沒核對的不算驗證過");
  assert.deepEqual(again(p), plain(p));
  assert.equal(activeGroup(pass(p, "static")).verified, false);
});

test("提前量和原本的設定檔一樣", () => {
  const { timing, belt } = JSON.parse(readFileSync(new URL("../../app/08_動態吸取/config.json", import.meta.url), "utf8"));
  assert.deepEqual({ right: timing.lead_time_s, left: Math.round((timing.lead_time_s + timing.left_lead_offset_s) * 1000) / 1000 }, KNOWN_LEAD);
  assert.equal(belt.speed_mm_s, KNOWN_TIMING.belt.speed);
});

test("直接用到手臂：後面照常要做；沒連線也能先載入", () => {
  const p = direct(emptyProgress(), "arm");
  assert.equal(firstOpen(p), "connect");
  assert.equal(firstOpen(pass(p, "connect")), "vision");
  assert.equal(p.stages.timing.status, "todo");
});

test("直接用：前面有洞不接受；重做或核對過就不再標沒核對，後面要重驗", () => {
  const p = upTo("connect");
  assert.equal(step(p, { type: "load", from: "original", ids: ["arm"], trust: true }), p);
  const q = step(direct(p), { type: "redo", id: "arm" });
  assert.deepEqual([q.stages.arm.trusted, q.stages.dynamic.status, q.stages.camera.trusted], [undefined, "recheck", true]);
  assert.equal("trusted" in q.stages.dynamic, false);
  const r = reuse(step(direct(p), { type: "verify" }), "camera");
  assert.deepEqual([r.stages.camera.trusted, r.stages.camera.unchecked], [undefined, undefined]);
});

test("載入再核對時選到展示頁：提前量也帶過來，動態可以快速核對", () => {
  const p = step(upTo("connect"), { type: "load", from: "original", ids: [...IDS, "dynamic"] });
  assert.deepEqual([p.stages.dynamic.status, p.stages.dynamic.last.data, canReuse(p, "dynamic"), showUnlocked(p)], ["recheck", { lead: KNOWN_LEAD }, true, false]);
});
