// 第 8 關「動態夾取」：只看 → 右臂早晚 → 左臂早晚 → 走到盒子（空跑）→ 單件實吸 → 混放連續 10 件。
// 前面的關沒過就不能啟動；每次啟動都要重新確認。運轉中一定有「結束」：做完手上這件才停，不是急停。
// 每一件的時間、判定、有沒有來得及都讀後端那一包；早晚、有沒有吸到、有沒有進盒只能由人說。
import { useEffect, useRef, useState } from "react";
import { ARM_IDS, connectionReady, isBusy } from "../data/contract.js";
import { ARMS, laneById } from "../scene/layout.js";
import { nextLead, STANDARD } from "./measure.js";
import { extraOf, leadsOf, missingBefore, nextStep, sideOf } from "./progress.js";
import { lacksOf, STAGE, stepAt, streakOf, touchOf } from "./show-view.js";
import { RUNS } from "./targets.js";
import { useJob } from "./use-job.js";

/** 每一步怎麼開：mode 給後端、toBox 有沒有走到盒子、live 開不開吸盤。 */
const HOW = Object.freeze({
  look: { mode: "check", toBox: false, live: false }, right: { mode: "dry", toBox: false, live: false, arms: ["right"] }, left: { mode: "dry", toBox: false, live: false, arms: ["left"] }, // 只動正在對的那一支
  box: { mode: "dry", toBox: true, live: false }, live: { mode: "live", toBox: true, live: true }, mix: { mode: "mix", toBox: true, live: true, auto: true },
});

/** 這一件結束了沒、結果對不對。expect 是放之前就知道的答案。 */
export function judgeItem(expect, item) {
  if (!item?.verdict) return null;
  if (item.verdict === "unknown") return "blur";
  if (item.verdict !== (expect.bad ? "defect" : "good") || item.product !== expect.product || item.lane !== expect.lane) return "wrong";

  if (!expect.bad || !item.arm) return "ok";
  return item.result === null ? null : item.result === "done" ? "ok" : item.reason;
}
/** 這一組要用的帶速與提前量。第一次從第 7 關量到的下降時間開始試。 */
export function settingsOf(progress) {
  const { timing, dynamic } = progress.stages, times = timing.data || timing.last?.data;
  const lead = { ...Object.fromEntries(ARM_IDS.map((arm) => [arm, times?.arms?.[arm]?.descend ?? 1])), ...dynamic.last?.data?.lead, ...dynamic.data?.lead };
  return { belt: times?.belt?.speed ?? null, lead };
}
/** 兩臂吸的時候左右多移幾 mm。 */
export const sidesOf = ({ stages: { dynamic } }) => sideOf(dynamic.data) || sideOf(dynamic.last?.data) || { right: 0, left: 0 };
/** 雙道時第 4 道多提前幾秒；0.5 是舊版在現場調好的。 */
export const extraNow = ({ stages: { dynamic } }) => extraOf(dynamic.data) ?? extraOf(dynamic.last?.data) ?? 0.5;

export function useDynamicStage({ source, devices, progress, active, away, quick, live, onStep, onNote, onQuick, onRedo, onNeedConnection, onLacking }) {
  const ready = connectionReady(devices), running = devices.dynamic, busy = isBusy(devices);
  const job = useJob({ devices: { ...devices, dynamic: null }, ready, busy, onNeedConnection });
  const [turning, setTurning] = useState(false), [people, setPeople] = useState(false);
  const [mine, setMine] = useState(null); // 這次運轉：{ id, step, list, lead }
  const [got, setGot] = useState({}); // 走到盒子、單件實吸：每一件的結果
  const [feel, setFeel] = useState(null), [mm, setMm] = useState(5); // 太早 early／太晚 late，差幾 mm
  const [after, setAfter] = useState(0), [round, setRound] = useState(0);
  const [done, setDone] = useState(false); // 這次運轉看完了，等人回答
  const ending = useRef(false);

  const step = quick ? ["right", "left"][round] || null : nextStep(progress, "dynamic")?.id || null;
  const { belt, lead: saved } = settingsOf(progress), lead = quick ? leadsOf(progress.stages.dynamic.last?.data) || saved : saved;
  const view = live.view, own = Boolean(mine && live.snap?.run?.id === mine.id && mine.step === step);
  const items = own ? view?.items || [] : [], t = own ? view.t : 0, stopped = own ? view.issues.find((one) => one.arm) || null : null;
  const todo = step === "box" ? RUNS.box.filter((one) => got[one.id] !== "ok") : step === "live" ? RUNS.live.filter((one) => got[one.id] !== "ok") : RUNS[step] || [];

  const restart = () => { setMine(null); setPeople(false); setGot({}); setFeel(null); setAfter(0); setDone(false); ending.current = false; job.setNote(null); };
  useEffect(() => { restart(); if (!active) { setTurning(false); setRound(0); } }, [step, active]);
  useEffect(() => { if (!ready && !busy && !running) { restart(); setTurning(false); } }, [ready, busy]);

  useEffect(() => { if (away) setPeople(false); }, [away]); // 去開了別的工具：之前的確認不算
  useEffect(() => { if (!running && job.note?.code === "end-timeout") job.setNote(null); }, [running, job.note]); // 真的停好了，「可能還在動」就收掉

  async function start() {
    if (missingBefore(progress, "dynamic").some((id) => id !== "connect")) { onLacking(); return; }
    if (running) return;
    const how = HOW[step], list = step === "live" ? [{ ...todo[0], from: 0 }] : todo.map((one, index) => (step === "box" ? { ...one, wait: index * 12 } : one));
    const result = await job.act(() => source.startDynamic({ ...how, belt, lead, side: sidesOf(progress), confirmed: people && turning, calibrated: missingBefore(progress, "dynamic").length === 0 }), people && turning);
    if (!result) { setPeople(false); return; }
    ending.current = false;
    setPeople(false); setDone(false); setFeel(null); setAfter(0);
    setMine({ id: result.run, step, list, lead: { ...lead } });
    if (!how.auto) source.test?.place(list); // 假資料：假裝有人放上去；真的由人照畫面放
  }
  async function end() {
    if (ending.current) return;
    ending.current = true;
    const result = await source.endDynamic().catch((error) => { console.error(error); return { ok: false, failures: [{ code: "no-answer" }] }; });
    if (!result.ok) { ending.current = false; if (!result.cancelled) job.setNote(result.failures[0]); }
  }

  // ---- 這次運轉走到哪了 ----
  const list = own ? mine.list : [];
  // 單件實吸：等「上一件之後的下一件」，重試多少次、中間多跑一件都對得上
  const rows = list.map((expect, index) => { const item = items.find((one) => (step === "live" ? one.id > expect.from : one.id === index + 1)) || null; return { expect, item, kind: judgeItem(expect, item) }; });
  const current = rows.at(-1) || null; // 單件實吸：現在這一件
  const { row, wrong } = step === "mix" ? streakOf(items, after, STANDARD.streak) : { row: [], wrong: null };
  const lacks = step === "mix" && row.length ? lacksOf(row) : [], full = step === "mix" && row.length >= STANDARD.streak && !lacks.length;
  const settled = own && !stopped && (step === "mix" ? full : step === "live" ? false : rows.length > 0 && rows.every((one) => one.kind));
  // 該看的都看完就自動結束，手臂先做完手上這件
  useEffect(() => {
    if (!settled || done) return;
    setDone(true);
    if (step === "box") setGot((old) => ({ ...old, ...Object.fromEntries(rows.map(({ expect, kind }) => [expect.id, kind])) }));
    end();
  }, [settled]);

  const first = rows[0]?.item || null, touch = first && first.arm ? touchOf(first) : null;
  const failed = ["right", "left", "look"].includes(step) ? rows.find((one) => one.kind && one.kind !== "ok") || null : null;
  const over = own && !running; // 手臂也停了
  const phase = running && running.run !== mine?.id ? "orphan" : running ? (running.ending ? "ending" : step === "live" && current?.kind === "ok" && current.expect.bad ? "ask" : "run")
    : over && done ? (failed ? "failed" : ["right", "left"].includes(step) ? (feel ? "adjust" : "feel") : step === "box" && rows.some((one) => got[one.expect.id] !== "ok") ? "failed" : "review") : "ready";

  /** 單件實吸：記下這一件，接著放下一件；全部好了就結束。 */
  function answer(kind) {
    const { expect, item } = current, next = { ...got, [expect.id]: kind };
    setGot(next);
    const rest = RUNS.live.filter((one) => next[one.id] !== "ok");
    if (!rest.length) { setDone(true); end(); return; }
    setMine((old) => ({ ...old, list: [...old.list, { ...rest[0], from: item.id }] }));
    source.test?.place([rest[0]]);
  }
  // 好品放行、判錯或來不及，後端就知道，不必問人
  useEffect(() => {
    if (step !== "live" || !own || !running || running.ending || !current?.kind) return;
    if (current.kind !== "ok" || !current.expect.bad) answer(current.kind);
  }, [step === "live" && `${rows.length}.${current?.kind}`]);

  const shift = feel === "early" ? -mm : mm, fresh = feel && belt ? nextLead(mine?.lead[step] ?? lead[step], shift, belt) : null;
  const next = () => { setDone(false); setMine(null); setFeel(null); };
  const actions = {
    turning: () => setTurning(!turning), people: () => setPeople(!people), start, end, redo: onRedo, again: next,
    feel: (kind) => { if (quick || kind === null) setFeel(kind); else { setFeel(kind); setMm(5); } }, mm: setMm,
    exact: () => {
      if (quick) { if (round + 1 >= 2) onQuick(); else setRound(round + 1); return; }
      onStep(step, { lead: { ...progress.stages.dynamic.data?.lead, [step]: mine.lead[step] } });
    },
    adopt: () => { onNote({ lead: { ...progress.stages.dynamic.data?.lead, [step]: fresh } }); next(); },
    answer,
    flip: (id) => setGot((old) => ({ ...old, [id]: old[id] === "ok" ? "seen" : "ok" })),
    broke: () => { setAfter(Math.max(after, ...row.map((one) => one.id))); },
    keep: () => onStep(step, step === "mix" ? { streak: row.length } : undefined),
    badMix: () => { setAfter(0); next(); },
  };

  const arm = step === "right" || step === "left" ? step : null, holding = ["feel", "adjust"].includes(phase) && touch !== null;
  const x = arm && (live.snap?.values?.arm?.[arm]?.pickX ?? progress.stages.arm.data?.[arm]?.pickX ?? ARMS[arm].pickX), y = arm && laneById[RUNS[arm][0].lane].center;
  return {
    step, quick, round, phase, rows, items, t, todo, got, belt, lead, mine, feel, mm, fresh, row, lacks, wrong, first, touch, failed, stopped, running, own,
    turning, people, job, busy, ready, actions, broken: live.broken, need: STANDARD.streak,
    current, lateMs: first?.lateMs ?? null, offset: first?.offset ?? null,
    waiting: own && first !== null && stepAt(first, STAGE.down) === null,
    lingering: over && done, hold: holding ? touch : null, // 跑完先停在最後的樣子，答完才收走
    work: active ? { reach: arm ? { x, y0: y - 26, y1: y + 26, from: 0, to: 0 } : null } : null,
    view: "overview", measuring: ["ask", "feel", "adjust", "review", "failed"].includes(phase),
    look: arm && active ? (holding ? { box: [x - 70, x + 70, y - 45, y + 45, 0, 75], yaw: arm === "right" ? -8 : 8, pitch: 34 } : { box: [180, 1130, -190, 560, 0, 220], yaw: -14, pitch: 34 }) : null,
  };
}
