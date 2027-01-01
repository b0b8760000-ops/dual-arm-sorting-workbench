// 第 7、8 關與展示網：判斷標準、假產線、播放頭、累計、存檔、假資料的失敗與防呆。
import test from "node:test";
import assert from "node:assert/strict";
import { createDemoShow } from "../src/data/demo-show.js";
import { createFakeShowSource } from "../src/data/fake-line.js";
import { createFakeSource } from "../src/data/fake-source.js";
import { demoRun, LEAD_RIGHT, snapshot, TRUTH } from "../src/data/line-sim.js";
import { createFeed } from "../src/flow/feed.js";
import { beltSpeed, judgeAgain, judgeTrials, nextLead, STANDARD } from "../src/flow/measure.js";
import { canReuse, emptyProgress, progressReducer as step, restoreProgress } from "../src/flow/progress.js";
import { outcome, STAGE, stepAt, streakOf, touchOf, viewAt } from "../src/flow/show-view.js";
import { STAGE_IDS } from "../src/flow/stages.js";
import { judgeItem, settingsOf } from "../src/flow/use-dynamic.js";
import { RUNS } from "../src/flow/targets.js";

const memory = () => { const kept = new Map(); return { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => { kept.set(key, value); }, removeItem: (key) => { kept.delete(key); } }; };
/** 時間由測試撥的假資料。 */
async function ready() {
  const clock = { now: 1_000_000 }, storage = memory();
  const source = createFakeSource({ storage, now: () => clock.now, wait: () => Promise.resolve() });
  await source.load(); source.test.connected();
  return { source, clock, storage };
}
const START = { mode: "dry", belt: TRUTH.belt, lead: LEAD_RIGHT, confirmed: true, calibrated: true };
const passAll = () => STAGE_IDS.reduce((p, id) => step(p, { type: "pass", id, result: "ok", at: 1, session: "s1", data: id === "dynamic" ? { lead: LEAD_RIGHT } : undefined }), emptyProgress());

test("時間：帶速按碼表 3 趟取中位數，差太多只標出來不擋；手臂要 5 趟都夠近", () => {
  assert.equal(beltSpeed(1000, 40), 25);
  assert.equal(judgeTrials([25, 25], "belt").pass, false);
  const good = judgeTrials([25, 24.8, 25.2], "belt"); assert.equal(good.pass, true); assert.equal(good.mid, 25); assert.equal(good.odd, null);
  const odd = judgeTrials([25, 27.2, 24.9], "belt"); assert.equal(odd.pass, true, "皮帶是定速，不擋"); assert.equal(odd.odd, 1); assert.equal(odd.mid, 25);
  assert.equal(judgeTrials([20, 25, 31], "belt").odd, 2);
  assert.equal(judgeTrials([1.1, 1.1, 1.1, 1.1], "arm").pass, false);
  assert.equal(judgeTrials([1.1, 1.12, 1.35, 1.1, 1.09], "arm").odd, 2);
  assert.equal(judgeAgain(25, 24.46, "belt").pass, true); assert.equal(judgeAgain(25.5, 24.46, "belt").pass, false);
  assert.equal(judgeAgain(1.18, 1.06, "arm").pass, false);
});

test("提前量：太晚就多提前、太早就少提前，照帶速換成秒", () => {
  assert.equal(nextLead(1.1, 5, 25), 1.3); assert.equal(nextLead(1.1, -5, 25), 0.9); assert.equal(nextLead(0.1, -20, 25), 0);
});

test("第 7 關假資料：碼表算帶速、可直接輸入；鏡頭測速只是參考；手臂慢一趟不能過", async () => {
  const { source } = await ready();
  assert.deepEqual((await source.timeBelt({ distance: 1000, seconds: 40.16 })).trial, { speed: 24.9, seconds: 40.16, distance: 1000 });
  assert.equal((await source.timeBelt({ distance: 1000, seconds: 1 })).failures[0].code, "out-of-range");
  assert.equal((await source.timeBelt({ distance: null, seconds: 40 })).failures[0].code, "not-number");
  assert.equal((await source.typeBelt({ speed: 24.9 })).speed, 24.9); assert.equal((await source.typeBelt({ speed: 500 })).failures[0].code, "out-of-range");
  assert.equal((await source.measureBelt()).speed, TRUTH.belt);
  source.test.toggleFault("sense.bias"); assert.ok(Math.abs((await source.measureBelt()).speed / TRUTH.belt - 1.1) < 0.01); source.test.toggleFault("sense.bias");
  source.test.toggleFault("belt.none"); assert.equal((await source.measureBelt()).failures[0].code, "no-eraser");
  for (const [arm, lane] of [["right", "L3"], ["left", "L2"]]) {
    assert.equal((await source.timeArm({ arm, lane, speed: 50, confirmed: false })).failures[0].code, "not-confirmed");
    const run = async () => { const list = []; for (let i = 0; i < 5; i += 1) list.push((await source.timeArm({ arm, lane, speed: 50, confirmed: true })).trial.descend); return judgeTrials(list, "arm"); };
    assert.equal((await run()).pass, true, arm);
    source.test.toggleFault(`time.${arm}`); assert.equal((await run()).pass, false, arm);
  }
});

test("假產線：提前量剛好就對準，少了就太晚；離太遠吸不到，程式仍以為做完", () => {
  const run = (lead) => snapshot({ ...demoRun(0, 1), lead }, 60000).items.find((one) => one.id === 1);
  assert.ok(Math.abs(run(LEAD_RIGHT).fake.gap) < 0.5);
  const late = run({ right: 1.1, left: 1.1 }); assert.ok(late.fake.gap > 4 && late.fake.gap < 7);
  const far = run({ right: 0.5, left: 0.5 }); assert.equal(far.fake.held, false); assert.equal(far.result, "done");
});

test("皮帶定速、鏡頭測速亂跳：±15% 與固定快 10% 都不跳過，而且吸得到", async () => {
  for (const sense of ["jitter", "bias"]) {
    const { source, clock } = await ready();
    source.test.toggleFault(`sense.${sense}`);
    await source.startDynamic({ ...START, mode: "show", live: true, toBox: true, auto: true });
    clock.now += 60000;
    const { items, missed, arms } = await source.readShow(), picked = items.filter((one) => one.arm && one.result);
    assert.ok(Math.max(...items.filter((one) => one.verdict).map((one) => Math.abs(one.speed / TRUTH.belt - 1))) > 0.09, "測速真的不準");
    assert.deepEqual(missed, {}); assert.ok(arms.right.done >= 3 && arms.left.done >= 3);
    for (const one of picked) { assert.equal(one.result, "done"); assert.equal(one.fake.held, true); assert.ok(Math.abs(one.fake.gap) < 1); }
  }
});

test("來不及的不吸，算未攔截，後面照常", async () => {
  const { source, clock } = await ready();
  await source.startDynamic({ ...START, live: true, toBox: true });
  source.test.place([RUNS.live[0]]);
  source.test.toggleFault("line.late"); source.test.place([{ ...RUNS.live[1], wait: 5 }, { ...RUNS.live[2], wait: 20 }]);
  clock.now += 30000;
  const { items, arms, missed, boxes } = await source.readShow();
  assert.deepEqual(items.map((one) => one.reason), [null, "too_late", null]);
  assert.equal(items[1].steps.length, 0, "來不及的那件手臂沒有動");
  assert.deepEqual(missed, { too_late: 1 });
  assert.equal(arms.right.done + arms.left.done, 2); assert.equal(Object.values(boxes).reduce((a, b) => a + b, 0), 2);
  assert.equal(judgeItem(RUNS.live[1], items[1]), "too_late"); assert.equal(judgeItem(RUNS.live[2], items[2]), "ok");
});

test("只看時手臂不動；空跑不算放盒次數", async () => {
  for (const [mode, moves] of [["check", false], ["dry", true]]) {
    const { source, clock } = await ready();
    await source.startDynamic({ ...START, mode, live: false });
    source.test.place([RUNS.right[0]]); clock.now += 20000;
    const snap = await source.readShow();
    assert.equal(snap.items[0].steps.length > 0, moves); assert.ok(Object.values(snap.boxes).every((count) => count === 0));
  }
});

test("防呆：校正沒過、沒確認、已在運轉都不能啟動；運轉中手動與量測鎖住", async () => {
  const { source } = await ready(), code = async (more) => (await source.startDynamic({ ...START, ...more })).failures?.[0].code;
  assert.equal(await code({ calibrated: false }), "not-calibrated"); assert.equal(await code({ confirmed: false }), "not-confirmed");
  assert.equal((await source.startDynamic(START)).ok, true);
  assert.equal(await code({}), "dynamic");
  assert.equal((await source.jog({ arm: "right", dir: "+X", step: 1, speed: 20, confirmed: true })).failures[0].code, "dynamic");
  assert.equal((await source.timeArm({ arm: "right", lane: "L3", speed: 50, confirmed: true })).failures[0].code, "dynamic");
  assert.equal((await source.endDynamic()).ok, true); assert.equal(source.getState().dynamic, null);
});

test("結束：等手上那件做完才停，不會中途放手", async () => {
  const { source, clock } = await ready();
  await source.startDynamic({ ...START, live: true, toBox: true });
  source.test.place([RUNS.live[0]]); clock.now += 8500; // 4 倍速：第 34 秒，正在送
  assert.equal((await source.readShow()).items[0].result, null);
  source.endDynamic();
  assert.equal((await source.readShow()).run.endedAt, null);
  clock.now += 10000;
  const last = await source.readShow();
  assert.ok(last.run.endedAt); assert.equal(last.items[0].result, "done");
});

test("手臂報錯：停在半路、列出異常；結束後那支要重新回原點", async () => {
  const { source, clock } = await ready();
  await source.startDynamic({ ...START, live: true, toBox: true });
  source.test.toggleFault("line.arm.right"); source.test.place([RUNS.live[0]]); clock.now += 15000;
  const snap = await source.readShow(), view = viewAt(snap, snap.t);
  assert.equal(view.issues[0].code, "arm-stopped"); assert.equal(view.arms.right.broken, true); assert.equal(view.arms.right.done, 0);
  await source.endDynamic();
  assert.equal(source.getState().arms.right.home, "fail"); assert.equal(source.getState().arms.left.home, "yes");
});

test("重新整理：還在運轉就接得回來並能結束；中途斷線或重開，運轉就沒了", async () => {
  const { source, clock, storage } = await ready();
  await source.startDynamic({ ...START, mode: "show", auto: true });
  const back = createFakeSource({ storage, now: () => clock.now, wait: () => Promise.resolve() });
  await back.load(); assert.equal(back.getState().dynamic?.mode, "show");
  assert.equal((await back.endDynamic()).ok, true); assert.equal(back.getState().dynamic, null);
  await back.startDynamic({ ...START, mode: "show", auto: true }); back.test.drop("left");
  assert.equal(back.getState().dynamic, null);
  const snap = await back.readShow(); assert.ok(snap.run.endedAt); assert.equal(snap.issues[0].code, "arm-lost");
});

test("兩個視窗讀同一份：展示網只有讀；第 8 關沒過 unlocked 是 false", async () => {
  const { source, clock, storage } = await ready(), show = createFakeShowSource({ storage, now: () => clock.now });
  assert.deepEqual(Object.keys(show).sort(), ["fake", "readShow", "test"]);
  assert.equal((await show.readShow()).unlocked, false);
  source.saveProgress(passAll()); await source.startDynamic({ ...START, mode: "show", auto: true }); clock.now += 20000;
  const a = await source.readShow(), b = await show.readShow();
  assert.deepEqual(a, b); assert.equal(b.unlocked, true); assert.ok(b.counts.ok + b.counts.ng > 3);
});

test("件數從頭累計：超過明細的 24 件也不會少；良率不算未判定", () => {
  const snap = snapshot(demoRun(0, 1), 600_000), total = snap.counts.ok + snap.counts.ng;
  assert.equal(snap.items.length, 24); assert.ok(total > 70);
  const view = viewAt(snap, snap.t); assert.equal(view.total, total);
  assert.equal(view.yield, (100 * snap.counts.ok) / total);
});

test("畫面只播到 t：還沒發生的判定、完成、放盒都先扣掉", () => {
  const snap = snapshot(demoRun(0, 1), 60000);
  for (let t = 0; t <= snap.t; t += 1.7) {
    const view = viewAt(snap, t), real = snapshot(demoRun(0, 1), t * 1000);
    assert.deepEqual(view.counts, real.counts, `${t}`); assert.deepEqual(view.boxes, real.boxes, `${t}`);
    for (const id of ["right", "left"]) { assert.equal(view.arms[id].done, real.arms[id].done); }
    assert.ok(view.items.every((one) => one.seen.t <= t && one.steps.every((two) => two.t <= t)));
  }
});

test("播放頭：不會超過最後收到的資料；資料停了就停、標中斷，恢復後接著播", async () => {
  let now = 0, dead = false;
  const feed = createFeed({ read: () => (dead ? new Promise(() => {}) : Promise.resolve(snapshot(demoRun(0, 1), now))), now: () => now, wall: () => now, visible: () => true });
  const run = async (ms) => { for (let i = 0; i < ms; i += 500) { now += 500; feed.tick(); await Promise.resolve(); await Promise.resolve(); assert.ok(!feed.snap || feed.playhead() <= feed.snap.t); } };
  feed.start(); await run(20000);
  assert.ok(feed.playhead() > 18); assert.equal(feed.broken, null);
  dead = true; await run(5000);
  const at = feed.playhead(); assert.equal(feed.broken.why, "no-answer");
  await run(10000); assert.equal(feed.playhead(), at);
  dead = false; await run(8000); assert.equal(feed.broken, null); assert.ok(feed.playhead() > at + 10);
  feed.stop();
});

test("混放：連續 10 件對才算；沒看清楚、漏掉都從頭算", () => {
  const good = (id) => ({ id, verdict: "good", result: null }), done = (id) => ({ id, verdict: "defect", result: "done" });
  assert.equal(streakOf([...Array(10)].map((_, i) => (i % 2 ? good(i + 1) : done(i + 1))), 0, 10).row.length, 10);
  const { row, wrong } = streakOf([good(1), done(2), { id: 3, verdict: "defect", result: "missed", reason: "too_late" }, good(4)], 0, 10);
  assert.equal(row.length, 1); assert.equal(wrong.id, 3);
  assert.equal(outcome({ verdict: "unknown" }), "wrong"); assert.equal(streakOf([good(1), good(2)], 1, 10).row.length, 1);
  assert.equal(STANDARD.streak, 10);
});

test("存檔：第 3 版的第 7、8 關只是示意，要重做；提前量沒量過不能沿用", () => {
  const old = JSON.parse(JSON.stringify(passAll())); old.version = 3;
  const p = restoreProgress(old);
  assert.equal(p.stages.vision.status, "passed"); assert.equal(p.stages.timing.status, "todo"); assert.equal(p.stages.dynamic.status, "todo");
  const original = step(emptyProgress(), { type: "use-group", id: "original" });
  assert.equal(canReuse(original, "timing"), true); assert.equal(canReuse(original, "dynamic"), false);
  assert.equal(settingsOf(original).belt, 24.46); assert.equal(settingsOf(original).lead.right, 1.06, "從量到的下降時間開始試");
  const redone = step(passAll(), { type: "redo", id: "timing" });
  assert.equal(redone.stages.dynamic.status, "recheck"); assert.equal(canReuse(redone, "dynamic"), true);
});

test("四道、兩種物品空跑都走得到盒子；同一支手臂排得開", async () => {
  const { source, clock } = await ready();
  await source.startDynamic({ ...START, toBox: true }); source.test.place(RUNS.box); clock.now += 60000;
  const { items } = await source.readShow();
  assert.equal(items.length, 8); assert.ok(items.every((one, i) => judgeItem(RUNS.box[i], one, TRUTH.belt) === "ok"));
  assert.ok(items.every((one) => touchOf(one) < stepAt(one, STAGE.carry)));
});

test("示範不用任何設備也會自己跑", async () => {
  let now = 50000; const demo = createDemoShow(() => now); now += 20000;
  const snap = await demo.readShow(); assert.equal(snap.run.mode, "show"); assert.ok(snap.counts.ng > 0);
});
