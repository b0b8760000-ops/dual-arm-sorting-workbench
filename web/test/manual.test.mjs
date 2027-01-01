import test from "node:test";
import assert from "node:assert/strict";
import * as THREE from "three";
import { forward, moveTip, solveDown, tipOf, toDeg, toRad } from "../src/arm/kinematics.js";
import { DEFAULT_DIRECTIONS, dirVector, LIMITS, observe, planJog, planJoint, planPose, robotToWorld, toRaw, worldToRobot } from "../src/arm/rules.js";
import { createSkeleton } from "../src/scene/robot.js";
import { createFakeSource } from "../src/data/fake-source.js";
import { connectionBroken, connectionReady } from "../src/data/contract.js";
import { connectFailures } from "../src/flow/connect.js";

const HOME = [0, 0, 0, 0, 0, 0];
const near = (a, b, gap, note) => assert.ok(Math.abs(a - b) <= gap, `${note || ""} ${a} ≠ ${b}`);
const yes = { program: true, camera: true, people: true, estop: true };
function make(extra) {
  const map = new Map();
  return createFakeSource({ storage: { getItem: (k) => map.get(k) ?? null, setItem: (k, v) => map.set(k, v) }, wait: async () => {}, ...extra });
}
const base = { speed: 20, confirmed: true };

test("算式和 3D 骨架一致", () => {
  for (const pose of [HOME, [30, 20, -40, 60, -35, 90], [-80, -20, 30, -100, -90, -200]]) {
    const arm = createSkeleton();
    arm.setAngles(toRad(pose)); arm.root.updateMatrixWorld(true);
    const want = arm.tip.getWorldPosition(new THREE.Vector3()), got = forward(toRad(pose)).p;
    near(want.x, got[0], 1e-6); near(want.y, got[1], 1e-6); near(want.z, got[2], 1e-6);
  }
});

test("走一小步：只有那一軸變，吸盤朝向不變", () => {
  for (const [dir, key, step] of [["+X", "x", 10], ["-Y", "y", -10], ["+Z", "z", 10]]) {
    const before = tipOf(HOME), plan = planJog("right", HOME, dir, 10), after = tipOf(plan.to);
    assert.equal(plan.ok, true);
    for (const axis of ["x", "y", "z"]) near(after[axis], before[axis] + (axis === key ? step : 0), 0.02, `${dir} ${axis}`);
    near(forward(toRad(plan.to)).R[8], forward(toRad(HOME)).R[8], 1e-4);
  }
});

test("左右臂都檢查範圍：超出說得出哪一軸、最多多少", () => {
  const edge = toDeg(solveDown({ th: 0, r: 0.278, z: 0.15 }));
  for (const arm of ["right", "left"]) {
    assert.deepEqual(planJog(arm, edge, "+X", 5), { ok: false, code: "out-of-range", name: "X", side: "max", limit: 280, unit: "mm" });
    assert.equal(planJog(arm, edge, "-X", 5).ok, true);
    assert.equal(planJoint(arm, HOME, 1, 20).ok, true);
    assert.equal(planPose(arm, [0, 71, 0, 0, 0, 0]).name, "J2");
    assert.equal(planJog(arm, HOME, "+X", 21).name, "步距");
    assert.equal(planJog(arm, HOME, "+X", NaN).code, "not-number");
  }
  assert.equal(planPose("right", [0, 60, 20, 0, 0, 0]).name, "Z", "太低會撞到皮帶");
  assert.equal(LIMITS.left.z[0], 20); assert.equal(LIMITS.right.z[0], 30);
  assert.equal(moveTip(HOME, { x: 280, y: 0, z: 260 }), null, "搆不到");
});

test("世界方向：現有設定和 3D 的擺法一致", () => {
  for (const arm of ["right", "left"]) for (const axis of ["X", "Y", "Z"]) for (const sign of ["+", "-"]) {
    const raw = toRaw(DEFAULT_DIRECTIONS[arm], sign + axis);
    assert.deepEqual(dirVector(arm, "arm", raw).map((v) => v + 0), dirVector(arm, "world", sign + axis).map((v) => v + 0), `${arm} ${sign}${axis}`);
  }
});

test("核對方向：一樣、相反、跑到另一軸", () => {
  const map = DEFAULT_DIRECTIONS.right; // X:-Y、Y:+X
  assert.deepEqual(observe(map, "X", "-Y", "+X"), { map, sure: "X" });
  assert.deepEqual(observe(map, "X", "-Y", "-X"), { map: { ...map, X: "+Y" }, sure: "X" });
  const turned = observe(map, "X", "-Y", "-Y");
  assert.deepEqual(turned, { map: { X: "+X", Y: "+Y", Z: "+Z" }, sure: "Y" });
});

test("世界座標換算：來回一致；原本那組從綠帶邊量", () => {
  for (const arm of ["right", "left"]) {
    const world = { x: 900, y: 150, z: 60 };
    assert.deepEqual(robotToWorld(arm, worldToRobot(arm, world)), world);
    assert.deepEqual(worldToRobot(arm, { ...world, y: 100 }, "belt"), worldToRobot(arm, world, "rail"));
  }
  assert.deepEqual(worldToRobot("right", { x: 900, y: 150, z: 60 }), { x: 219, y: 20, z: 60 });
});

test("手動：沒連線、沒確認都不會動", async () => {
  const s = make();
  assert.equal((await s.jog({ arm: "right", dir: "+X", step: 5, ...base })).failures[0].code, "not-ready");
  s.test.connected();
  const before = s.getState().arms.right.pose;
  assert.equal((await s.jog({ arm: "right", dir: "+X", step: 5, speed: 20, confirmed: false })).failures[0].code, "not-confirmed");
  assert.equal((await s.suction({ arm: "left", action: "on" })).failures[0].code, "not-confirmed");
  assert.equal((await s.jog({ arm: "right", dir: "+X", step: 5, speed: 101, confirmed: true })).failures[0].name, "速度");
  assert.equal(s.getState().arms.right.pose, before);
});

test("手動：一步做完才收下一步，另一支手臂也要等", async () => {
  let done;
  const s = make({ wait: () => new Promise((r) => { done = r; }) });
  s.test.connected();
  const first = s.jog({ arm: "right", dir: "+X", step: 5, ...base });
  for (const arm of ["right", "left"]) assert.equal((await s.jog({ arm, dir: "+X", step: 5, ...base })).failures[0].code, "busy");
  assert.equal((await s.homeArms(["left"])).failures[0].code, "busy");
  assert.deepEqual(s.getState().arms.right.pose, HOME, "移動中讀數不變");
  assert.ok(s.getState().arms.right.moving);
  done();
  assert.equal((await first).ok, true);
  near(tipOf(s.getState().arms.right.pose).x, tipOf(HOME).x + 5, 0.02);
});

test("移動失敗：停在半路，要重新回原點", async () => {
  const s = make();
  s.test.connected(); s.test.toggleFault("move.left");
  const result = await s.jog({ arm: "left", dir: "+X", step: 10, ...base });
  assert.equal(result.failures[0].code, "move-failed");
  near(tipOf(s.getState().arms.left.pose).x, tipOf(HOME).x + 5, 0.2);
  assert.equal(connectionBroken(s.getState()), true);
  assert.deepEqual(connectFailures(s.getState()), [{ device: "arm.left", code: "home-failed" }]);
  assert.equal((await s.jog({ arm: "left", dir: "+X", step: 1, ...base })).ok, false);
  assert.equal((await s.homeArms(["left"])).ok, true);
  assert.equal(connectionReady(s.getState()), true);
});

test("斷線：做到一半的動作作廢，另一支不受影響", async () => {
  let done;
  const s = make({ wait: () => new Promise((r) => { done = r; }) });
  s.test.connected();
  const pending = s.jog({ arm: "right", dir: "+Z", step: 10, ...base });
  s.test.drop("right"); done();
  assert.equal((await pending).cancelled, true);
  assert.deepEqual(connectFailures(s.getState()), [{ device: "arm.right", code: "arm-lost" }]);
  assert.equal(s.getState().arms.right.moving, null);
  assert.equal(s.getState().arms.left.home, "yes");
});

test("開畫面不會讓手臂斷線；重新掃描才會", async () => {
  const s = make();
  s.test.connected();
  const arms = s.getState().arms;
  for (const id of ["main", "left", "right"]) assert.equal((await s.viewCamera(id)).ok, true);
  assert.equal(s.getState().arms, arms);
  await s.scanCameras();
  assert.equal(s.getState().arms.right.link, "off");
});

test("動態：校正沒過、沒確認都不能啟動；運轉中手動與掃描都鎖住", async () => {
  const s = make();
  s.test.connected();
  assert.equal((await s.startDynamic({ mode: "dry", confirmed: true, calibrated: false })).failures[0].code, "not-calibrated");
  assert.equal((await s.startDynamic({ mode: "dry", confirmed: false, calibrated: true })).failures[0].code, "not-confirmed");
  assert.equal((await s.startDynamic({ mode: "dry", confirmed: true, calibrated: true })).ok, true);
  for (const job of [s.jog({ arm: "right", dir: "+X", step: 5, ...base }), s.suction({ arm: "right", action: "on", confirmed: true }), s.scanCameras(), s.homeArms(), s.viewCamera("left"), s.release()]) {
    assert.equal((await job).failures[0].code, "dynamic");
  }
  assert.equal((await s.viewCamera("main")).ok, true);
  await s.endDynamic();
  assert.equal((await s.jog({ arm: "right", dir: "+X", step: 5, ...base })).ok, true);
});

test("重開：手臂停在原來的姿勢、未連線；移動中重新整理要重新回原點", async () => {
  const map = new Map(), storage = { getItem: (k) => map.get(k) ?? null, setItem: (k, v) => map.set(k, v) };
  let hold = false;
  const s = make({ storage, wait: () => (hold ? new Promise(() => {}) : Promise.resolve()) });
  await s.claim(yes); await s.scanCameras(); await s.connectArms(); await s.homeArms();
  hold = true;
  s.jog({ arm: "right", dir: "+X", step: 10, ...base });
  const again = make({ storage });
  await again.load();
  assert.equal(again.getState().arms.right.home, "no");
  assert.equal(again.getState().arms.right.moving, null);
  assert.equal(again.getState().arms.left.home, "yes");
  const pose = again.getState().arms.right.pose, session = again.getState().session;
  again.test.restart();
  assert.deepEqual(again.getState().arms.right.pose, pose);
  assert.equal(again.getState().arms.right.link, "off");
  assert.notEqual(again.getState().session, session);
});
