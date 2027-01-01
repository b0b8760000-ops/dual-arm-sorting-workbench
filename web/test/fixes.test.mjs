// 三批檢查後補的測試（2026-12-26）：座標換算、速度與步距、混放要混過、結束有交代、換機、改設定另開一組、3D 照設定值。
import test from "node:test";
import assert from "node:assert/strict";
import { ARM_IDS } from "../src/data/contract.js";
import { demoRun, LEAD_RIGHT, snapshot } from "../src/data/line-sim.js";
import { createFakeSource } from "../src/data/fake-source.js";
import { badSpeed, badStep, drawnFrame, toArm, toWorld, worldToRobot } from "../src/arm/rules.js";
import { judgeVerdict } from "../src/flow/measure.js";
import { activeGroup, canReuse, emptyProgress, progressReducer as step, restoreProgress } from "../src/flow/progress.js";
import { lacksOf, STAGE, stepAt, streakOf, touchOf, viewAt } from "../src/flow/show-view.js";
import { STAGE_IDS } from "../src/flow/stages.js";
import { beltX, poseOf, spotOf } from "../src/scene/line.js";
import { armLocal } from "../src/scene/motion.js";
import { laneById } from "../src/scene/layout.js";

const passAll = () => STAGE_IDS.reduce((p, id) => step(p, { type: "pass", id, result: "ok", at: 1, session: "s1" }), emptyProgress());

test("手動座標：用後端給的換算；歪的、帶面不是 0 的也來回一樣；沒給就和 3D 相同", () => {
  for (const arm of ARM_IDS) {
    const plain = toArm(drawnFrame(arm), { x: 900, y: 150, z: 60 }), old = worldToRobot(arm, { x: 900, y: 150, z: 60 });
    for (const key of ["x", "y", "z"]) assert.ok(Math.abs(plain[key] - old[key]) < 1e-6);
  }
  const frame = { own: true, matrix: [[0.02, 1.01, -30], [-0.99, 0.03, 900]], lanes: [{ id: "L4", y: 64, z: 37.7 }, { id: "L3", y: 126, z: 35.7 }] };
  const at = toArm(frame, { x: 840, y: 130, z: 10 });
  assert.equal(at.z, 45.7, "離皮帶 10 mm＝那一道的帶面再加 10");
  assert.deepEqual(toWorld(frame, at), { x: 840, y: 130, z: 10 });
});

test("速度最多 50；步距只收正的", async () => {
  assert.equal(badSpeed(50), null); assert.equal(badSpeed(51).code, "out-of-range");
  assert.equal(badStep(-5, "mm").side, "min"); assert.equal(badStep(5, "mm"), null);
  const source = createFakeSource({ wait: () => Promise.resolve() }); await source.load(); source.test.connected();
  assert.equal((await source.jog({ arm: "right", dir: "+Z", step: -5, speed: 20, confirmed: true })).ok, false);
  assert.equal((await source.jog({ arm: "right", dir: "-Z", step: 2, speed: 20, confirmed: true, paper: true })).failures[0].limit, 1, "手拿著紙時一步最多 1 mm");
  assert.equal((await source.suction({ arm: "right", action: "on" })).failures[0].code, "not-confirmed");
  assert.equal((await source.suction({ arm: "right", action: "off" })).ok, true, "關吸盤隨時能按");
});

test("混放：全是好品、只有一支手臂、只有一種物品，都不能過；滿 24 件以上也接得下去", () => {
  const good = (id, product = "tape") => ({ id, verdict: "good", product, arm: null, result: null }), bad = (id, arm, product = "eraser") => ({ id, verdict: "defect", product, arm, result: "done" });
  const all = [...Array(12)].map((_, i) => good(i + 1));
  assert.deepEqual(lacksOf(streakOf(all, 0, 10).row), ["right", "left", "eraser"]);
  const mixed = [...all, bad(13, "right"), bad(14, "left"), good(15)], { row } = streakOf(mixed, 0, 10);
  assert.equal(row.length, 14, "混齊那一件就停"); assert.deepEqual(lacksOf(row), []);
  const slipped = [...mixed.slice(0, 13), { ...bad(14, "left"), result: "missed", reason: "stale" }];
  assert.equal(streakOf(slipped, 0, 10).row.length, 0, "漏一件就從頭算");
});

test("結束後每件瑕疵都有交代：瑕疵＝完成＋沒攔到", () => {
  for (const endAt of [23, 31, 37, 48, 61]) {
    const run = { ...demoRun(0, 1), endAt }, snap = snapshot(run, 400_000), view = viewAt(snap, snap.t);
    assert.ok(snap.run.endedAt);
    assert.equal(view.counts.ng, ARM_IDS.reduce((sum, id) => sum + view.arms[id].done + view.arms[id].missed, 0), `${endAt}`);
  }
  const cut = snapshot({ ...demoRun(0, 1), abortAt: 40, abortAs: { code: "arm-lost", arm: "right" } }, 400_000);
  assert.equal(cut.counts.ng, ARM_IDS.reduce((sum, id) => sum + cut.arms[id].done + cut.arms[id].missed, 0));
});

test("換 COM：每一組的手動都整關重做，不能沿用；換鏡頭：每一組的鏡頭都要重驗", () => {
  const two = step(passAll(), { type: "redo", id: "timing" }), next = step(two, { type: "wired", ports: true, cameras: true });
  assert.equal(next.stages.manual.status, "todo"); assert.equal(canReuse(next, "manual"), false); assert.equal(next.stages.camera.status, "recheck");
  for (const one of next.groups.filter((row) => row.stages)) { assert.equal(one.stages.manual.last, null, one.id); assert.notEqual(one.stages.camera.status, "passed", one.id); }
  assert.ok(next.groups.every((one) => one.verified === (one.id === "original")));
});

test("驗證過的組改設定：另開一組、記得從哪裡來；從頭做的沒有來源", () => {
  const done = passAll(), forked = step(done, { type: "fork" });
  assert.notEqual(forked.group, done.group); assert.equal(activeGroup(forked).from, done.group);
  assert.equal(forked.groups.find((one) => one.id === done.group).verified, true);
  assert.equal(step(forked, { type: "fork" }), forked, "還沒驗證的不必再開");
  assert.equal(activeGroup(step(done, { type: "new-group" })).from, null);
  assert.equal(activeGroup(restoreProgress(JSON.parse(JSON.stringify(forked)))).from, done.group);
  const old = JSON.parse(JSON.stringify(done)); old.groups.forEach((one) => delete one.from);
  assert.ok(restoreProgress(old).groups.every((one) => !("from" in one)), "舊存檔沒記來源，不亂補");
});

test("物品跑到別的道：當成重放，不算判錯", () => { assert.equal(judgeVerdict({ bad: true }, "lane"), "again"); });

test("3D：沒有「對準物品」也會演；吸取點和高度照設定；物品只看固定帶速", () => {
  const snap = snapshot(demoRun(0, 1), 90_000), item = snap.items.find((one) => one.arm === "right" && one.result === "done"), touch = touchOf(item);
  const values = { arm: { right: { pickX: 870, hover: 45, safe: 110, release: 90 } } };
  const direct = { ...item, steps: item.steps.filter((one) => one.name !== STAGE.align && one.name !== STAGE.wait) };
  const want = armLocal("right", [870, item.y, item.product === "tape" ? 16 : 15]);
  for (const one of [item, direct]) {
    const pose = poseOf("right", [one], touch, values);
    Object.values(pose).forEach((value, i) => assert.ok(Math.abs(value - Object.values(want)[i]) < 1e-3, `${i}`));
  }
  assert.equal(spotOf(values, "right").x, 870); assert.equal(spotOf(null, "left").hover, 60);
  assert.equal(beltX({ seen: { x: 200, t: 2 }, speed: 40, judgedAt: 3 }, 25, 12), 450);
  assert.ok(laneById[item.lane] && stepAt(item, STAGE.down) !== null);
});
