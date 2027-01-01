import test from "node:test";
import assert from "node:assert/strict";
import { canOperate, canReuse, emptyProgress, firstOpen, iconState, progressReducer as step, restoreProgress, showUnlocked } from "../src/flow/progress.js";
import { STAGE_IDS } from "../src/flow/stages.js";
import { createFakeSource } from "../src/data/fake-source.js";
import { connectFailures, connectStep } from "../src/flow/connect.js";

const passAll = () => STAGE_IDS.reduce((p, id) => step(p, { type: "pass", id, result: "ok", at: 1, session: "s1" }), emptyProgress());
const yes = { program: true, camera: true, people: true, estop: true };
const fakeStorage = () => { const m = new Map(); return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, v) }; };
const make = (extra) => createFakeSource({ storage: fakeStorage(), wait: async () => {}, ...extra });

test("前面沒過，後面不能動設備", () => {
  let p = emptyProgress();
  assert.equal(canOperate(p, "connect"), true);
  assert.equal(canOperate(p, "manual"), false);
  p = step(p, { type: "pass", id: "connect", result: "ok", at: 1, session: "s1" });
  assert.equal(canOperate(p, "manual"), true);
  assert.equal(canOperate(p, "camera"), false);
});

test("重做鏡頭：下游變黃、上游不變、展示網鎖回去", () => {
  let p = passAll();
  assert.equal(showUnlocked(p), true);
  p = step(p, { type: "redo", id: "camera" });
  assert.deepEqual(STAGE_IDS.map((id) => iconState(p, id)), ["ok", "ok", "idle", "recheck", "recheck", "recheck", "recheck", "recheck"]);
  assert.equal(showUnlocked(p), false);
  assert.equal(canOperate(p, "dynamic"), false);
});

test("沿用上次：要有上次的結果才行，沿用後變綠、結果不變", () => {
  let p = step(passAll(), { type: "redo", id: "arm" });
  assert.equal(canReuse(p, "arm"), true);
  p = step(p, { type: "pass", id: "arm", mode: "reuse" });
  assert.equal(p.stages.arm.status, "passed");
  assert.equal(p.stages.arm.last.result, "ok");
  const fresh = step(emptyProgress(), { type: "pass", id: "arm", mode: "reuse" });
  assert.equal(fresh.stages.arm.status, "todo");
  assert.equal(canReuse(step(passAll(), { type: "redo", id: "connect" }), "connect"), false);
});

test("沒做過的關不會變黃", () => {
  let p = step(emptyProgress(), { type: "pass", id: "camera", result: "ok", at: 1 });
  p = step(p, { type: "redo", id: "camera" });
  assert.equal(p.stages.arm.status, "todo");
});

test("換一次開機：只有第 1 關要重做", () => {
  const p = step(passAll(), { type: "session", session: "s2" });
  assert.equal(p.stages.connect.status, "recheck");
  assert.equal(firstOpen(p), "connect");
  assert.equal(p.stages.dynamic.status, "passed");
  assert.equal(step(passAll(), { type: "session", session: "s1" }).stages.connect.status, "passed");
});

test("存檔讀回來回到同一關；壞掉的存檔不會當成通過", () => {
  const p = step(passAll(), { type: "go", id: "vision" });
  assert.deepEqual(restoreProgress(JSON.parse(JSON.stringify(p))), p);
  assert.deepEqual(restoreProgress(null), emptyProgress());
  assert.equal(restoreProgress({ version: 1, current: "x", stages: { arm: { status: "passed" } } }).stages.arm.status, "todo");
});

test("連線：四項沒全勾就拿不到控制權", async () => {
  const s = make();
  assert.equal((await s.claim({ ...yes, people: false })).ok, false);
  assert.equal(s.getState().claimed, false);
  assert.equal((await s.scanCameras()).ok, false);
});

test("連線：從頭走到完成", async () => {
  const s = make();
  const at = () => connectStep(s.getState(), false);
  assert.equal(at(), "checks");
  await s.claim(yes); assert.equal(at(), "cameras");
  await s.scanCameras(); assert.equal(at(), "arms");
  await s.connectArms(); assert.equal(at(), "home");
  await s.homeArms(); assert.equal(at(), "verify");
  assert.equal((await s.verifyConnection()).ok, true);
});

test("三種失敗：說得出是哪一個，修好再做就過", async () => {
  const s = make();
  await s.claim(yes);
  s.test.toggleFault("camera.right");
  assert.deepEqual((await s.scanCameras()).failures, [{ device: "camera.right", code: "camera-missing" }]);
  assert.equal(connectStep(s.getState(), false), "cameras");
  assert.equal((await s.scanCameras()).ok, true);

  s.test.toggleFault("link.left");
  await s.connectArms();
  assert.deepEqual(connectFailures(s.getState()), [{ device: "arm.left", code: "arm-unreachable" }]);
  assert.equal(s.getState().arms.right.link, "on");
  assert.equal((await s.connectArms(["left"])).ok, true);

  s.test.toggleFault("home.right");
  await s.homeArms();
  assert.deepEqual(connectFailures(s.getState()), [{ device: "arm.right", code: "home-failed" }]);
  assert.equal(s.getState().arms.left.home, "no", "右臂卡住時左臂不能動");
  assert.equal((await s.homeArms()).ok, true);
  assert.equal(connectStep(s.getState(), false), "verify");
});

test("重新整理：做到一半的動作不當成完成；隔天要重新連線", async () => {
  const storage = fakeStorage();
  let clock = new Date(2026, 11, 24, 10).getTime();
  let release;
  const s = createFakeSource({ storage, now: () => clock, wait: (ms) => (ms === 2600 ? new Promise((r) => { release = r; }) : Promise.resolve()) });
  await s.claim(yes); await s.scanCameras(); await s.connectArms();
  const pending = s.homeArms();
  await Promise.resolve();
  assert.equal(s.getState().arms.right.home, "busy");
  const again = createFakeSource({ storage, now: () => clock });
  await again.load();
  assert.equal(again.getState().arms.right.home, "no");
  assert.equal(connectStep(again.getState(), false), "home");
  assert.equal(again.getState().session, s.getState().session);
  clock += 24 * 3600 * 1000;
  const tomorrow = createFakeSource({ storage, now: () => clock });
  await tomorrow.load();
  assert.notEqual(tomorrow.getState().session, s.getState().session);
  assert.equal(tomorrow.getState().claimed, false);
  release(); await s.release(); await pending;
});
