// 使用者 2026-12-25 的決定：靜態夾取可略過、誤差一直看得到、設定可還原、左右鏡頭轉正。
import assert from "node:assert/strict";
import { test } from "node:test";
import { canOperate, emptyProgress, errorsOf, firstOpen, iconState, missingBefore, progressReducer as step, restoreProgress, showUnlocked } from "../src/flow/progress.js";
import { STAGE_IDS } from "../src/flow/stages.js";
import { frameOf, project } from "../src/scene/lens.js";
import { CAMERA_CROSSES } from "../src/flow/targets.js";
import { fieldName, fieldValue } from "../src/ui/fields.js";

const pass = (p, id, data) => step(p, { type: "pass", id, result: "ok", at: 1, session: "s1", data });
const upTo = (...ids) => ids.reduce((p, id) => pass(p, id), emptyProgress());
const FRONT = ["connect", "manual", "camera", "arm"], BACK = ["vision", "timing", "dynamic"];

test("第 5 關略過、沒做、要重驗：都不擋後面，也不擋展示網", () => {
  let p = step(upTo(...FRONT), { type: "skip", id: "static" });
  assert.equal(p.stages.static.status, "skipped"); assert.equal(iconState(p, "static"), "skipped");
  assert.equal(firstOpen(p), "vision"); assert.deepEqual(missingBefore(p, "dynamic"), ["vision", "timing"]);
  for (const id of BACK) { assert.ok(canOperate(p, id)); p = pass(p, id); }
  assert.ok(showUnlocked(p)); assert.equal(firstOpen(p), null);
  assert.equal(p.groups.find((one) => one.id === p.group).verified, true, "略過也算這一組驗證過");
  assert.equal(restoreProgress(JSON.parse(JSON.stringify(p))).stages.static.status, "skipped", "重新整理還是略過");
  assert.ok(showUnlocked(upTo(...FRONT, ...BACK)), "沒按略過、直接往下也行");
});

test("略過之後想做：回來做；在驗證過的組裡做，不另開一組，也不讓後面變黃", () => {
  let p = step(upTo(...FRONT, ...BACK), { type: "skip", id: "static" });
  p = step(p, { type: "unskip", id: "static" }); assert.equal(p.stages.static.status, "todo");
  p = step(p, { type: "redo", id: "static" }); assert.equal(p.groups.length, upTo(...FRONT).groups.length);
  assert.ok(showUnlocked(p));
  p = pass(p, "static", { runs: {} }); assert.equal(iconState(p, "static"), "ok"); assert.ok(showUnlocked(p));
  const q = step(p, { type: "skip", id: "static" }); assert.equal(q, p, "已經通過的不能變成略過");
});

test("只有第 5 關能略過", () => {
  for (const id of STAGE_IDS.filter((one) => one !== "static")) { const p = upTo(...FRONT.slice(0, 1)); assert.equal(step(p, { type: "skip", id }), p, id); }
  const bad = JSON.parse(JSON.stringify(upTo(...FRONT))); bad.stages.camera.status = "skipped";
  assert.equal(restoreProgress(bad).stages.camera.status, "todo", "存檔被改成略過也不算");
});

test("誤差：沒量是空的；沒過紅、過了綠、要重驗黃；重做就清掉", () => {
  const tones = (p) => errorsOf(p).map((one) => one.tone);
  let p = upTo("connect", "manual");
  assert.deepEqual(errorsOf(p).map((one) => one.id), ["camera.main", "camera.left", "camera.right", "arm.right", "arm.left"]);
  assert.deepEqual(tones(p), ["none", "none", "none", "none", "none"]);
  p = step(p, { type: "error", id: "camera", key: "main", error: 1.7 }); assert.equal(tones(p)[0], "bad");
  p = step(p, { type: "error", id: "camera", key: "main", error: 0.4 }); assert.equal(tones(p)[0], "ok");
  p = pass(p, "camera", { main: { checks: [{ id: "A", error: 0.2 }] }, left: { checks: [{ id: "A", error: 1 }, { id: "B", error: 2.2 }] } });
  assert.deepEqual(errorsOf(p).slice(0, 2).map((one) => one.error), [0.4, 2.2], "沒記到的從量測結果找最大的");
  p = restoreProgress(JSON.parse(JSON.stringify(p))); assert.equal(errorsOf(p)[0].error, 0.4, "重新整理還在");
  p = step(p, { type: "error", id: "arm", key: "right", error: 0.8 }); p = pass(p, "arm", {});
  p = step(p, { type: "redo", id: "camera" }); assert.deepEqual(tones(p).slice(0, 4), ["none", "none", "none", "old"]);
});

test("手臂重新對點：舊的核對誤差不再顯示，另一支不變", () => {
  let p = upTo("connect", "manual", "camera");
  for (const arm of ["right", "left"]) { p = step(p, { type: "step", id: "arm", step: `${arm}.check`, data: { [arm]: { pickX: 1, checks: [{ id: "A", error: 1 }] } } }); p = step(p, { type: "error", id: "arm", key: arm, error: 1 }); }
  p = step(p, { type: "undo", id: "arm", steps: ["right.points", "right.check"] });
  assert.deepEqual(errorsOf(p).slice(3).map((one) => one.error), [null, 1]); assert.equal(p.stages.arm.data.right.pickX, 1);
});

test("還原：量測結果換回那時候的，動態要重驗；原本那組不動", () => {
  const p = upTo(...FRONT, ...BACK), old = Object.fromEntries(STAGE_IDS.slice(1).map((id) => [id, p.stages[id]])), made = step(p, { type: "new-group" });
  const back = step(made, { type: "restored", stages: { ...old, camera: { ...old.camera, data: { main: 1 } } } });
  assert.deepEqual(back.stages.camera.data, { main: 1 }); assert.equal(back.stages.dynamic.status, "recheck"); assert.equal(showUnlocked(back), false);
  assert.equal(step({ ...p, group: "original" }, { type: "restored", stages: old }).stages.dynamic.status, "passed");
});

test("左右鏡頭是直的；十字都在畫面裡；轉了方向，畫面大小跟著換", () => {
  assert.deepEqual([frameOf("main"), frameOf("left"), frameOf("right")], [[1280, 720], [720, 1280], [720, 1280]]);
  assert.deepEqual(frameOf("left", { left: 0 }), [1280, 720]);
  for (const id of ["main", "left", "right"]) for (const one of [...CAMERA_CROSSES[id].fit, ...CAMERA_CROSSES[id].check]) {
    const [u, v] = project(id, [one.x, one.y]), [w, h] = frameOf(id); assert.ok(u > 20 && u < w - 20 && v > 20 && v < h - 20, `${id} ${one.id}`);
  }
});

test("寫入前的欄位看得懂", () => {
  assert.equal(fieldValue(10, "belt.speed_tolerance_ratio"), "不跳過"); assert.equal(fieldValue(0.03, "belt.speed_tolerance_ratio"), "差 3%");
  assert.equal(fieldName("timing.use_item_speed"), "用鏡頭測速"); assert.equal(fieldValue(false, "timing.use_item_speed"), "否");
});
