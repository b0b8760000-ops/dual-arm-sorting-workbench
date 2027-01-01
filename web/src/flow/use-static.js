// 第 5 關「靜態夾取」：停帶、放一件、鏡頭找到、夾起放進盒子，再由人說有沒有吸到、有沒有進盒。
// 四道 × 兩種物品（兩臂、四個盒子都會用到），每種成功 1 次，共 8 次。每夾一次就存一次。整關可以略過。quick＝每臂只夾一次。
import { useEffect, useState } from "react";
import { ARM_IDS, connectionReady, isBusy } from "../data/contract.js";
import { laneById } from "../scene/layout.js";
import { goodRuns, STANDARD } from "./measure.js";
import { canOperate, nextStep, uncheckedCameras } from "./progress.js";
import { LANE_IDS, lanesFrom, PRODUCTS } from "./targets.js";
import { useJob } from "./use-job.js";

const SPEED = 20;
const QUICK = [["L3", "eraser"], ["L2", "tape"]];

export function useStaticStage({ source, devices, progress, active, away, quick, onStep, onNote, onQuick, onRedo, onVerify, onNeedConnection }) {
  const ready = connectionReady(devices), busy = isBusy(devices);
  const job = useJob({ devices, ready, busy, onNeedConnection });
  const [stopped, setStopped] = useState(false), [people, setPeople] = useState(false); // 皮帶停了、人離開了：都要人確認
  const [phase, setPhase] = useState("lay"); // lay 放物品｜found 找到了｜pick 正在夾｜ask 問結果｜miss 沒吸到｜fall 沒進盒
  const [item, setItem] = useState(null);
  const [round, setRound] = useState(0); // quick：夾到第幾件

  const counted = canOperate(progress, "static"), runs = progress.stages.static.data?.runs || {};
  const count = (lane, product) => goodRuns(runs, `${lane}.${product}`, counted);
  const lane = quick ? QUICK[round]?.[0] || null : nextStep(progress, "static")?.id || null;
  const product = quick ? QUICK[round]?.[1] || null : lane && (PRODUCTS.find((id) => count(lane, id) < STANDARD.picks) || PRODUCTS[1]);
  const arm = lane && laneById[lane].arm;
  const spot = lane && lanesFrom(progress.stages.camera.data || progress.stages.camera.last?.data, devices.frames).find((one) => one.id === lane);
  const lineX = arm && (progress.stages.arm.data?.[arm]?.pickX || (arm === "right" ? 840 : 993));

  const unchecked = Boolean(arm) && uncheckedCameras(progress).includes(arm); // 這一臂的鏡頭略過了：找到的位置不能信

  const restart = () => { setPhase("lay"); setItem(null); setPeople(false); job.setNote(null); };
  useEffect(() => { restart(); if (!active) { setStopped(false); setRound(0); } }, [active]);
  useEffect(() => { if (!ready && !busy) { restart(); setStopped(false); } }, [ready, busy]);

  useEffect(() => { if (away) { setPeople(false); if (phase === "found") { setPhase("lay"); setItem(null); } } }, [away]); // 去開了別的工具：手臂和物品可能都動過

  /** 記下這一次。兩種物品都夾成了，這一道就完成。 */
  function record(sucked, placed) {
    setPeople(false); setItem(null);
    if (quick) {
      if (!sucked || !placed) { setPhase(sucked ? "fall" : "miss"); return; }
      setPhase("lay");
      if (round + 1 >= QUICK.length) onQuick(); else setRound(round + 1);
      return;
    }
    const key = `${lane}.${product}`, next = { ...runs, [key]: [...(runs[key] || []), { sucked, placed, trial: !counted }] };
    const full = PRODUCTS.every((id) => goodRuns(next, `${lane}.${id}`, counted) >= STANDARD.picks);
    if (full) onStep(lane, { runs: next }); else onNote({ runs: next });
    setPhase(sucked && placed ? "lay" : sucked ? "fall" : "miss");
  }
  const actions = {
    verify: onVerify,
    find: async () => {
      if (unchecked) { job.remind(); return; }
      const got = await job.act(() => source.findItem({ arm, lane, product }), stopped);
      if (got) { setItem(got.item); setPhase("found"); }
    },
    pick: async () => {
      if (!people) { job.remind(); return; }
      setPhase("pick");
      const got = await job.act(() => source.pickOnce({ arm, item, speed: SPEED, confirmed: people }), people);
      setPhase(got ? "ask" : "lay");
      if (!got) { setItem(null); setPeople(false); }
    },
    both: () => record(true, true), missed: () => record(false, false), fell: () => record(true, false),
    retry: () => { setPhase("lay"); setItem(null); setPeople(false); }, // 人又要靠近，之前的確認不算
    stopped: () => setStopped(!stopped), people: () => setPeople(!people),
    redo: onRedo,
  };

  const work = !active || !lane ? null : { item: devices.item, place: phase === "lay" && !devices.task ? { x: lineX, y: spot.center, product } : null };
  return {
    lane, product, arm, unchecked, phase, item, stopped, people, busy, ready, job, actions, work, quick, round, total: QUICK.length,
    lanes: LANE_IDS, count, tries: (id, kind) => (runs[`${id}.${kind}`] || []).filter((run) => counted ? !run.trial : true),
    need: STANDARD.picks, view: "static", arms: ARM_IDS,
    look: phase === "pick" || !lane ? null : { box: arm === "right" ? [690, 1160, -190, 300, 0, 200] : [690, 1160, 90, 560, 0, 200], yaw: arm === "right" ? -14 : 14, pitch: ["lay", "found"].includes(phase) ? 56 : 38 },
    measuring: phase === "ask",
  };
}
