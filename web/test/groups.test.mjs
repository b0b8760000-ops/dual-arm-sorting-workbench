import test from "node:test";
import assert from "node:assert/strict";
import { activeGroup, armReady, canReuse, emptyProgress, GROUP_STAGES, missingBefore, nextStep, progressReducer as step, restoreProgress, stepMark, stepsDone, worldDirections } from "../src/flow/progress.js";
import { STEPS } from "../src/flow/steps.js";
import { DEFAULT_DIRECTIONS } from "../src/arm/rules.js";

const pass = (p, id, more) => step(p, { type: "pass", id, result: "ok", at: 1, session: "s1", ...more });
const upTo = (...ids) => ids.reduce((p, id) => pass(p, id), emptyProgress());
const doAll = (p, id) => STEPS[id].reduce((q, one) => step(q, { type: "step", id, step: one.id }), p);

test("步驟：做完一步存一步，讀回來還在；沒存的那一步是下一步", () => {
  let p = upTo("connect", "manual", "camera");
  p = step(p, { type: "go", id: "arm" });
  p = step(p, { type: "step", id: "arm", step: "right.points" });
  p = step(p, { type: "session", session: "s2" }); // 重開
  p = restoreProgress(JSON.parse(JSON.stringify(p)));
  assert.equal(p.current, "arm");
  assert.equal(p.stages.connect.status, "recheck");
  assert.equal(p.stages.arm.steps["right.points"], "done");
  p = pass(p, "connect", { session: "s2" });
  assert.equal(nextStep(p, "arm").id, "right.check");
});

test("前面沒過：可以試做，但不能標通過；前面過了之後試做的要重來", () => {
  let p = doAll(upTo("connect"), "camera");
  assert.equal(stepMark(p, "camera", "edge"), "trial");
  assert.equal(nextStep(p, "camera"), null);
  assert.equal(stepsDone(p, "camera"), false);
  assert.equal(pass(p, "camera"), p);
  p = pass(p, "manual");
  assert.equal(nextStep(p, "camera").id, "edge");
  assert.equal(stepsDone(doAll(p, "camera"), "camera"), true);
});

test("動態：列得出前面缺哪幾關", () => {
  assert.deepEqual(missingBefore(upTo("connect", "manual"), "dynamic"), ["camera", "arm", "vision", "timing"]);
});

test("座標直達：哪支手臂的第 4 關真的過了才開", () => {
  let p = upTo("connect", "manual", "camera");
  for (const part of ["points", "check", "place"]) p = step(p, { type: "step", id: "arm", step: `right.${part}` });
  assert.equal(armReady(p, "right"), true);
  assert.equal(armReady(p, "left"), false);
  const trial = doAll(upTo("connect"), "arm");
  assert.equal(armReady(trial, "right"), false, "試做不算");
  p = pass(p, "arm");
  assert.equal(armReady(p, "left"), true);
  assert.equal(armReady(step(p, { type: "redo", id: "camera" }), "right"), false, "上游重做後要重驗");
});

test("世界方向：三軸都核對完才有；重做就鎖回去；通過後帶著走", () => {
  let p = upTo("connect");
  const save = (axis, map) => { p = step(p, { type: "step", id: "manual", step: `right.${axis}`, data: { directions: { right: map } } }); };
  save("X", { X: "-Y" });
  assert.equal(worldDirections(p, "right"), null);
  save("Z", DEFAULT_DIRECTIONS.right);
  assert.deepEqual(worldDirections(p, "right"), DEFAULT_DIRECTIONS.right);
  p = pass(p, "manual");
  p = step(p, { type: "redo", id: "manual" });
  assert.equal(worldDirections(p, "right"), null);
  p = step(p, { type: "pass", id: "manual", mode: "reuse" });
  assert.deepEqual(worldDirections(p, "right"), DEFAULT_DIRECTIONS.right);
});

test("校正分組：換組再換回來，兩邊都沒變；換組後動態要重驗", () => {
  const mine = upTo("connect", ...GROUP_STAGES);
  assert.equal(activeGroup(mine).verified, true);
  const old = step(mine, { type: "use-group", id: "original" });
  assert.equal(activeGroup(old).name, "原本");
  assert.equal(old.stages.connect.status, "passed", "連線不跟著換");
  assert.ok(canReuse(old, "camera"));
  assert.equal(worldDirections(old, "left"), null, "快速核對之前不能用");
  assert.deepEqual(worldDirections(step(old, { type: "pass", id: "manual", mode: "reuse" }), "left"), DEFAULT_DIRECTIONS.left);
  const back = step(old, { type: "use-group", id: "new-1" });
  assert.deepEqual(back.stages.arm, mine.stages.arm);
  assert.equal(back.stages.dynamic.status, "recheck");
  assert.deepEqual(restoreProgress(JSON.parse(JSON.stringify(old))), old);
});

test("驗證過的組不會被改：重做會另開一組", () => {
  let p = step(pass(emptyProgress(), "connect"), { type: "use-group", id: "original" });
  const before = JSON.stringify(p.stages.camera);
  p = step(p, { type: "redo", id: "camera" });
  assert.equal(p.group, "new-2");
  assert.equal(p.stages.camera.status, "todo");
  assert.equal(JSON.stringify(p.groups.find((one) => one.id === "original").stages.camera), before);
  assert.equal(step(p, { type: "new-group" }).group, "new-3");
});

test("第 1 批的存檔讀得進來，算成新的一組", () => {
  const p = restoreProgress({ version: 1, current: "camera", session: "s1", stages: { connect: { status: "passed", last: { result: "已連線", at: 1 } } } });
  assert.equal(p.current, "camera"); assert.equal(p.stages.connect.status, "passed"); assert.equal(p.group, "new-1");
});
