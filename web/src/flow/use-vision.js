// 第 6 關「辨識」：選模型 → 試看（畫面上有框，可換模型、邊看邊調信心值）→ 皮帶轉著，照順序放已知的好品、瑕疵 → 和答案比。
// 一組 4 件要連續都對：沒看清楚只重放那一件，判錯整組重來。quick＝好品、瑕疵各一件。
import { useEffect, useRef, useState } from "react";
import { camerasReady, isBusy } from "../data/contract.js";
import { judgeVerdict } from "./measure.js";
import { nextStep } from "./progress.js";
import { lanesFrom, QUICK_TRIALS, TRIALS } from "./targets.js";
import { useJob } from "./use-job.js";

export function useVisionStage({ source, devices, progress, active, quick, onStep, onQuick, onRedo, onNeedConnection }) {
  const ready = devices.claimed && camerasReady(devices), busy = isBusy(devices);
  const job = useJob({ devices, ready, busy, onNeedConnection });
  const [models, setModels] = useState([]), [choice, setChoice] = useState(null);
  const [turning, setTurning] = useState(false); // 皮帶在轉：要人確認
  const [running, setRunning] = useState(false);
  const [got, setGot] = useState({}); // { 物品 id: "good" | "defect" | "unknown" }
  const [stop, setStop] = useState(null); // 停在哪一件：{ id, kind: "again" | "wrong" }
  const alive = useRef(0), sending = useRef(null), unsent = useRef(null); // unsent：拉了還沒送出的信心值
  const [conf, setConf] = useState(null), [limits, setLimits] = useState(null); // 試看：信心值

  const step = quick ? "quick" : nextStep(progress, "vision")?.id || null;
  const list = quick ? QUICK_TRIALS : TRIALS[step] || [];
  const model = (quick ? progress.stages.vision.last?.data?.model : progress.stages.vision.data?.model) || null;
  const lanes = lanesFrom(progress.stages.camera.data || progress.stages.camera.last?.data, devices.frames);

  const restart = () => { alive.current += 1; setGot({}); setStop(null); setRunning(false); job.setNote(null); };
  useEffect(restart, [step, active]);
  useEffect(() => { if (!active) { setTurning(false); setChoice(null); } }, [active]);
  useEffect(() => { if (!ready && !busy) { restart(); setTurning(false); } }, [ready, busy]);
  useEffect(() => { if (active && !models.length) source.listModels().then((all) => { setModels(all); }).catch(console.error); }, [active]);

  /** 把最後拉到的信心值送出去；沒存成要說出來。 */
  async function flush() {
    clearTimeout(sending.current);
    const next = unsent.current;
    if (!next) return true;
    unsent.current = null;
    try {
      const got = await source.setConf({ conf: next });
      if (got.ok) return true;
      job.setNote(got.failures?.[0] || { code: "no-answer" });
    } catch (error) { console.error(error); job.setNote({ code: "no-answer" }); }
    unsent.current ??= next;
    return false;
  }

  // 試看：辨識開著，每幾秒說一聲還在看；離開這一步它自己會關
  const trying = active && step === "try" && ready;
  useEffect(() => {
    if (!trying) return undefined;
    let live = true;
    const keep = () => source.tryVision().then((got) => { if (live && !got.ok && got.failures?.[0]?.code !== "busy") job.setNote(got.failures[0]); }).catch(console.error);
    source.getConf().then((got) => { if (live && got.ok) { setConf(got.conf); setLimits(got.limits); } }).catch(console.error);
    keep();
    const timer = setInterval(keep, 4000);
    return () => { live = false; clearInterval(timer); flush(); };
  }, [trying]);

  const chosen = choice || models.find((one) => one.now)?.id || null;
  const next = list.find((one) => !["right"].includes(got[one.id] && judgeVerdict(one, got[one.id]))) || null;
  const finished = list.length > 0 && !next;

  async function run() {
    if (!turning) { job.remind(); return; }
    const mine = (alive.current += 1);
    let seen = stop?.kind === "wrong" ? {} : got;
    setGot(seen); setStop(null); setRunning(true);
    for (const piece of list) {
      if (seen[piece.id] && judgeVerdict(piece, seen[piece.id]) === "right") continue;
      const { [piece.id]: gone, ...rest } = seen;
      seen = rest; setGot(seen);
      const result = await job.act(() => source.judgeNext({ expect: { product: piece.product, bad: piece.bad, lane: piece.lane }, model }));
      if (mine !== alive.current) return;
      if (!result) break;
      seen = { ...seen, [piece.id]: result.verdict };
      setGot(seen);
      const kind = judgeVerdict(piece, result.verdict);
      if (kind !== "right") { setStop({ id: piece.id, kind }); break; }
    }
    setRunning(false);
  }
  const actions = {
    choose: (id) => { if (!busy) { setChoice(id); job.setNote(null); } },
    use: async () => { const done = chosen && await job.act(() => source.useModel({ id: chosen })); if (done) onStep("model", { model: chosen }); },
    turning: () => setTurning(!turning),
    run,
    keep: () => { if (!finished) return; if (quick) onQuick(); else onStep(step, { [step]: got }); },
    redo: onRedo,
    // 試看
    conf: (key, value) => { const next = { ...conf, [key]: value }; setConf(next); unsent.current = next; clearTimeout(sending.current); sending.current = setTimeout(flush, 150); },
    swap: async (id) => { if (id === model) return; const done = await job.act(() => source.useModel({ id })); if (done) { onStep("model", { model: id }); source.tryVision().catch(console.error); } },
    seen: async () => { if (await flush()) onStep("try", {}); }, // 最後一次拉的存好了才往下
  };

  const watch = devices.watch && { ...devices.watch, y: lanes.find((lane) => lane.id === devices.watch.lane).center };
  return {
    step, quick, list, got, stop, next, finished, running, turning, models, chosen, model, busy, ready, job, actions, conf, limits,
    work: active ? { watch: watch || null } : null, view: "pass", measuring: finished || Boolean(stop),
    show: active && step !== "model" && Boolean(step),
  };
}
