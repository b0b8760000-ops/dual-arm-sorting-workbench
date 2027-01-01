// 補回來的功能：運轉設定、認設備、試看。只測進度怎麼變。
import test from "node:test";
import assert from "node:assert/strict";
import { createFakeSource } from "../src/data/fake-source.js";
import { activeGroup, emptyProgress, showUnlocked, nextStep, progressReducer as step } from "../src/flow/progress.js";
import { extraNow, settingsOf, sidesOf } from "../src/flow/use-dynamic.js";
import { STEPS } from "../src/flow/steps.js";
import { poseOf } from "../src/scene/line.js";
import { armWorld } from "../src/scene/motion.js";

const ALL = ["connect", "manual", "camera", "arm", "static", "vision", "timing", "dynamic"];
const pass = (p, id, more) => step(p, { type: "pass", id, result: "ok", at: 1, session: "s1", ...more });
const done = () => pass(ALL.reduce((p, id) => pass(p, id), emptyProgress()), "timing", { data: { belt: { speed: 24.5, how: "measured", trials: [1, 2] }, lead: { right: 2, left: 2 } } });
const marks = (p) => Object.fromEntries(ALL.map((id) => [id, p.stages[id].status]));

test("運轉設定套用後：第 8 關照樣能跑，標沒核對過；帶速改成人填的定速", () => {
  const before = done(), after = step(before, { type: "tuned", belt: 26 });
  assert.deepEqual(marks(after), marks(before));
  assert.deepEqual([after.stages.dynamic.trusted, activeGroup(after).verified], [true, false]);
  assert.deepEqual(after.stages.timing.data.belt, { speed: 26, how: "typed", trials: [] });
  assert.deepEqual(after.stages.timing.data.lead, { right: 2, left: 2 });
  const same = step(before, { type: "tuned", belt: null });
  assert.deepEqual(same.stages.timing.data, before.stages.timing.data);
  assert.equal(same.stages.dynamic.trusted, true);
});

test("認設備：換鏡頭 → 鏡頭和它後面的要重驗；換序列埠 → 手動整關重做、手臂要重驗；沒變就不動", () => {
  const before = done();
  assert.equal(step(before, { type: "wired", cameras: false, ports: false }), before);
  assert.deepEqual(marks(step(before, { type: "wired", cameras: true, ports: false })), { ...marks(before), camera: "recheck", arm: "recheck", static: "recheck", vision: "recheck", timing: "recheck", dynamic: "recheck" });
  assert.deepEqual(marks(step(before, { type: "wired", cameras: false, ports: true })), { ...marks(before), manual: "todo", arm: "recheck", static: "recheck", dynamic: "recheck" });
});

test("第 6 關多一步「試看」，排在選模型後面；假資料也接得上", async () => {
  assert.deepEqual(STEPS.vision.map((one) => one.id), ["model", "try", "good", "bad"]);
  const p = step(ALL.slice(0, 5).reduce((q, id) => pass(q, id), emptyProgress()), { type: "step", id: "vision", step: "model", data: { model: "best-9" } });
  assert.equal(nextStep(p, "vision").id, "try");
  assert.equal(nextStep(step(p, { type: "step", id: "vision", step: "try", data: {} }), "vision").id, "good");
  const source = createFakeSource({});
  const conf = await source.getConf();
  assert.deepEqual(conf.conf, { item: 0.5, eraser: 0.15, tape: 0.25 });
  assert.equal((await source.setConf({ conf: { ...conf.conf, item: 0.7 } })).conf.item, 0.7);
  assert.equal((await source.getConf()).conf.item, 0.7);
  const found = await source.listDevices();
  assert.equal(found.cameras.length, 3);
  assert.deepEqual((await source.setDevices({ cameras: null, ports: { right: "COM5", left: "COM3" } })).changed, { cameras: false, ports: true });
  assert.equal((await source.getTune()).tune.first.right, "L3");
});

test("調整：改提前量、換模型都不擋展示；標沒核對過；驗證過的組不動", () => {
  let p = step(ALL.slice(0, 1).reduce((q, id) => pass(q, id), emptyProgress()), { type: "load", from: "original", ids: ["manual", "camera", "arm", "vision", "timing", "dynamic"], trust: true });
  p = step(step(p, { type: "lead", lead: { right: 0.95, left: 1.4 } }), { type: "model", model: "m2" });
  assert.deepEqual(settingsOf(p).lead, { right: 0.95, left: 1.4 });
  assert.deepEqual([p.stages.vision.data.model, p.stages.vision.trusted, showUnlocked(p)], ["m2", true, true]);
  assert.equal(step(p, { type: "lead", lead: { right: 0, left: 1 } }), p, "不合理的不收");
  const sure = done();
  assert.equal(activeGroup(sure).verified, true);
  assert.equal(step(sure, { type: "lead", lead: { right: 1, left: 1 } }), sure);
  assert.deepEqual(settingsOf(step(step(sure, { type: "fork" }), { type: "lead", lead: { right: 1, left: 1.2 } })).lead, { right: 1, left: 1.2 });
});

test("左右微調：存在這一組，沒調過是 0，載入到別組會帶過去，太大不收", () => {
  const p = step(done(), { type: "fork" }), tuned = step(p, { type: "lead", lead: { right: 1, left: 1.2 }, side: { right: 2.5, left: 0 } });
  assert.deepEqual([sidesOf(p), sidesOf(tuned), settingsOf(tuned).lead], [{ right: 0, left: 0 }, { right: 2.5, left: 0 }, { right: 1, left: 1.2 }]);
  assert.deepEqual(sidesOf(step(tuned, { type: "lead", lead: { right: 1, left: 1.2 }, side: { right: 50, left: 0 } })), { right: 2.5, left: 0 });
  const fresh = step(step(tuned, { type: "new-group" }), { type: "load", from: tuned.group, ids: ["manual", "camera", "arm", "vision", "timing", "dynamic"], trust: true });
  assert.deepEqual(sidesOf(fresh), { right: 2.5, left: 0 });
});

test("雙道：第 4 道多提前存在這一組；沒調過用舊版的 0.5；3D 照各道的位置畫，做完停在下一道", () => {
  const p = step(done(), { type: "fork" }), tuned = step(p, { type: "lead", lead: { right: 1, left: 1.2 }, side: { right: 0, left: 0 }, extra: 0.3 });
  assert.deepEqual([extraNow(p), extraNow(tuned), extraNow(step(tuned, { type: "lead", lead: { right: 1, left: 1 }, extra: 9 }))], [0.5, 0.3, 0.3]);
  const values = { arm: { right: { pickX: 840, lines: { L3: 750, L4: 1120 }, hover: 40, safe: 100, release: 90 } } };
  const item = (lane, y, from, next) => ({ arm: "right", lane, y, product: "tape", result: "done", next, down: 1, steps: ["排定吸取", "對準物品", "等待到達", "下降吸取", "送往收集盒", "放入收集盒", "回等待點"].map((name, k) => ({ name, t: from + [0, 0.1, 1, 2, 4, 7, 8][k] })) });
  const items = [item("L3", 146, 10, "L4"), item("L4", 84, 25, "L3")], at = (t) => armWorld("right", poseOf("right", items, t, values));
  assert.ok(Math.abs(at(5)[0] - 750) < 1, "先等在第 3 道"); assert.ok(Math.abs(at(13)[0] - 750) < 1); assert.ok(Math.abs(at(24)[0] - 1120) < 1, "接著等在第 4 道");
  assert.ok(Math.abs(at(28)[0] - 1120) < 1); assert.ok(Math.abs(at(45)[0] - 750) < 1, "最後回第 3 道");
});

test("調整還沒過第 8 關也能先填提前量，第 8 關接著用", () => {
  const p = step(pass(emptyProgress(), "connect"), { type: "lead", lead: { right: 0.9, left: 1.1 } });
  assert.deepEqual([p.stages.dynamic.status, settingsOf(p).lead], ["todo", { right: 0.9, left: 1.1 }]);
});
