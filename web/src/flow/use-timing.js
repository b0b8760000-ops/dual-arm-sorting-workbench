// 第 7 關「時間」：皮帶多快 → 右臂下降與一圈多久 → 左臂。
// 皮帶是定速：人看橡皮擦走過尺上兩個記號，按「開始」「到了」，量 3 趟取中位數；差太多的那趟標出來，可以重量，不擋。
// 鏡頭測的速度會跳，只當參考。也可以直接輸入已經知道的帶速。
// 手臂連量 5 趟，每一趟都要離中位數夠近才算穩。quick＝各量一趟，和上次存的比。
import { useEffect, useRef, useState } from "react";
import { ARM_IDS, connectionReady, isBusy } from "../data/contract.js";
import { ARMS, laneById } from "../scene/layout.js";
import { TRUTH } from "../data/line-sim.js";
import { judgeAgain, judgeTrials, median, STANDARD } from "./measure.js";
import { nextStep } from "./progress.js";
import { useJob } from "./use-job.js";

const SPEED = 50;
export const TIMED = Object.freeze({ right: "L3", left: "L2" }); // 空走時用哪一道
const PARTS = Object.freeze(["belt", ...ARM_IDS]);
const GATE = 200; // 3D 示意：第一個記號畫在哪
/** 拿哪個數字判斷穩不穩：皮帶看速度，手臂看下降。 */
const valueOf = (part, trial) => (part === "belt" ? trial.speed : trial.descend);
export const kindOf = (part) => (part === "belt" ? "belt" : "arm");

export function useTimingStage({ source, devices, progress, active, away, quick, onStep, onQuick, onRedo, onNeedConnection }) {
  const ready = connectionReady(devices), busy = isBusy(devices);
  const job = useJob({ devices, ready, busy, onNeedConnection });
  const [kept, setKept] = useState({ step: null, list: [] }); // 換一項時，上一項的不能算進來
  const [now, setNow] = useState(null); // 正在量第幾趟（從 0 算）
  const [turning, setTurning] = useState(false), [people, setPeople] = useState(false);
  const [again, setAgain] = useState({}); // quick：{ belt: { value, pass, gap, limit }, … }
  const [lap, setLap] = useState(null); // 碼表：按「開始」的時刻
  const [distance, setDistance] = useState(STANDARD.timing.distance); // 兩個記號離幾 mm
  const [typing, setTyping] = useState(false), [typed, setTyped] = useState(null); // 直接輸入帶速
  const [seen, setSeen] = useState(null); // 鏡頭測到的，只當參考
  const alive = useRef(0);

  const step = quick ? "quick" : nextStep(progress, "timing")?.id || null;
  const trials = kept.step === step ? kept.list : [], setTrials = (list) => setKept({ step, list });
  const row = progress.stages.timing, data = quick ? row.last?.data : row.data;
  const kind = step && kindOf(step), judged = judgeTrials(trials.map((one) => valueOf(step, one)), kind || "belt");
  const running = now !== null;

  const restart = () => { alive.current += 1; setTrials([]); setNow(null); setPeople(false); setAgain({}); setLap(null); setTyping(false); setTyped(null); setSeen(null); job.setNote(null); };
  useEffect(restart, [step, active]);
  useEffect(() => { if (!active) setTurning(false); }, [active]);
  useEffect(() => { if (!ready && !busy) { restart(); setTurning(false); } }, [ready, busy]);

  useEffect(() => { if (away) setPeople(false); }, [away]); // 去開了別的工具：之前的確認不算

  const lapOf = (part) => () => source.timeArm({ arm: part, lane: TIMED[part], product: "eraser", speed: SPEED, confirmed: people });
  const compared = (part, value) => { const saved = part === "belt" ? data.belt.speed : data.arms[part].descend; return { value, saved, ...judgeAgain(value, saved, kindOf(part)) }; };
  /** 橡皮擦到第二個記號了。 */
  async function arrive() {
    if (!lap) return;
    const seconds = Math.round((performance.now() - lap.at) / 10) / 100;
    setLap(null);
    const got = await job.act(() => source.timeBelt({ distance, seconds }));
    if (!got) return;
    if (quick) setAgain({ belt: compared("belt", got.trial.speed) }); else setTrials([...trials, got.trial]);
  }
  /** 一趟接一趟量到 want 趟；中間沒量到就停下，已經量到的留著。 */
  async function measure(from, want) {
    if (!people) { job.remind(); return; }
    const mine = (alive.current += 1);
    let list = from;
    setTrials(list);
    while (list.length < want) {
      setNow(list.length);
      const got = await job.act(lapOf(step));
      if (mine !== alive.current) return;
      if (!got) break;
      list = [...list, got.trial];
      setTrials(list);
    }
    setNow(null); setPeople(false);
  }
  async function compare() {
    if (!people) { job.remind(); return; }
    const mine = (alive.current += 1);
    let rows = { belt: again.belt };
    setAgain(rows);
    for (const part of ARM_IDS) {
      setNow(PARTS.indexOf(part));
      const got = await job.act(lapOf(part));
      if (mine !== alive.current) return;
      if (!got) break;
      rows = { ...rows, [part]: compared(part, got.trial.descend) };
      setAgain(rows);
      if (!rows[part].pass) break;
    }
    setNow(null); setPeople(false);
  }
  const need = step === "belt" ? STANDARD.timing.belt : STANDARD.timing.trials;
  const actions = {
    turning: () => setTurning(!turning), people: () => setPeople(!people),
    begin: () => { if (busy) return; if (!turning) { job.remind(); return; } if (!ready) { onNeedConnection(); return; } job.setNote(null); setLap({ at: performance.now(), id: `lap-${Date.now()}` }); },
    arrive, cancel: () => setLap(null),
    distance: (value) => { if (!lap) setDistance(value); },
    dropLast: () => { if (!busy && !lap && !running) setTrials(trials.slice(0, -1)); }, // 自己知道按錯了
    dropOdd: () => setTrials(trials.filter((_, index) => index !== judged.odd)),
    type: (on) => { setTyping(on); job.setNote(null); }, typed: setTyped,
    useTyped: async () => { const got = await job.act(() => source.typeBelt({ speed: typed }), Number.isFinite(typed)); if (got) onStep("belt", { belt: { speed: got.speed, how: "typed", trials: [] } }); },
    /** 鏡頭自己測一次：只給人對照。 */
    peek: async () => { const got = await job.act(() => source.measureBelt(), turning); if (got) setSeen(got.speed); },
    start: () => measure(trials, need),
    odd: () => measure(trials.filter((_, index) => index !== judged.odd), trials.length),
    all: () => measure([], need),
    compare, recheck: () => setAgain({}), finish: onQuick, redo: onRedo,
    keep: () => {
      if (!judged.pass) return;
      const round = (value) => Math.round(value * 100) / 100;
      if (step === "belt") onStep("belt", { belt: { speed: round(judged.mid), how: "timed", trials: trials.map((one) => one.speed) } });
      else onStep(step, { arms: { ...data?.arms, [step]: { descend: round(judged.mid), cycle: round(median(trials.map((one) => one.cycle))), trials: trials.map((one) => one.descend) } } });
    },
  };

  const part = quick ? (running ? PARTS[now] : "belt") : step, belting = part === "belt" && !(quick && again.belt);
  const far = Number.isFinite(distance) ? Math.min(1300, Math.max(200, distance)) : STANDARD.timing.distance;
  // 假資料、模擬設備沒有真的皮帶可以看：3D 裡照真的帶速走一塊橡皮擦給人按
  const ride = lap && source.test ? { id: lap.id, product: "eraser", bad: false, lane: "L3", ms: (distance / TRUTH.belt) * 1000, from: GATE, to: GATE + far, verdict: null } : null;
  return {
    step, quick, part, trials, judged, now, running, again, data, turning, people, job, busy, ready, actions, need, parts: PARTS, belting, lap, distance, typing, typed, seen,
    matched: quick && PARTS.every((one) => again[one]?.pass), mismatch: PARTS.find((one) => again[one] && !again[one].pass) || null,
    values: trials.map((one) => valueOf(step, one)),
    work: active ? { watch: ride || devices.watch || null, gates: belting && !devices.watch && !typing ? [GATE, GATE + far] : null } : null,
    show: active && Boolean(devices.watch), measuring: !running && !lap && trials.length >= need,
    view: part === "belt" ? "pass" : "teach", look: active && belting && !devices.watch ? { box: [GATE - 60, GATE + far + 60, laneById.L4.y0 - 40, ARMS.left.y - 60, 0, 60], yaw: -10, pitch: 46 } : null,
  };
}
