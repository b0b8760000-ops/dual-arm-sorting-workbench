// 連線的流程：把設備狀態變成「現在是哪一拍、哪些卡、主按鈕做什麼」。
// 第 1 關和「重新連線」卡用同一份；差別只在重新連線不看示範（quick）。
import { useCallback, useEffect, useRef, useState } from "react";
import { allChecked, ARM_IDS, armLost, CHECK_IDS, connectionBroken } from "../data/contract.js";
import { connectBusy, connectFailures, connectStep } from "./connect.js";

const NONE = Object.fromEntries(CHECK_IDS.map((id) => [id, false]));

export function useConnect({ source, devices, passed, active, quick, onPass, onBreak }) {
  const [checks, setChecks] = useState(NONE); // 只留在記憶體：重新整理就要重新確認
  const [started, setStarted] = useState(false);
  const [working, setWorking] = useState(null); // claim | cameras | arms | home | verify
  const [nudge, setNudge] = useState(0); // 還沒確認就按主按鈕：讓該按的卡晃一下
  const [askClear, setAskClear] = useState(true); // 回原點前要不要再問一次「人員已離開」；重新整理後也要問
  const [noAnswer, setNoAnswer] = useState(false);
  const [restart, setRestart] = useState(() => armLost(source.getState())); // 斷線或要重新掃描：從現場四項重來
  const lock = useRef(false);

  const step = restart ? "checks" : connectStep(devices, passed);
  const failures = passed || restart ? [] : connectFailures(devices);
  const busy = working !== null || connectBusy(devices);

  /** 一次只做一件事；連按不會排隊。 */
  const act = useCallback(async (name, job) => {
    if (lock.current) return null;
    lock.current = true;
    setWorking(name);
    setNoAnswer(false);
    try {
      const result = await job();
      // 有東西壞了，表示有人要靠近設備：手臂再動之前要重新確認人員離開
      if (!result.ok && !result.cancelled) { setChecks((old) => ({ ...old, people: false })); setAskClear(true); }
      return result;
    } catch (error) {
      console.error(error);
      setNoAnswer(true);
      setAskClear(true);
      setChecks((old) => ({ ...old, people: false }));
      return null;
    } finally {
      lock.current = false;
      setWorking(null);
    }
  }, []);

  const verify = () => act("verify", async () => {
    const result = await source.verifyConnection();
    if (result.ok) onPass();
    return result;
  });
  /** 掃描完人會去看鏡頭、摸設備：回原點前一定要重新確認「人員已離開」。 */
  const scan = async () => { const got = await act("cameras", source.scanCameras); setChecks((old) => ({ ...old, people: false })); setAskClear(true); return got; };

  const run = {
    checks: async () => {
      if (!allChecked(checks)) { setNudge((n) => n + 1); return; }
      const got = await act("claim", () => source.claim(checks));
      if (!got?.ok) return;
      setRestart(false);
      onBreak(); // 掃描會讓兩臂斷線，先把「已連線」收掉
      await scan();
    },
    cameras: scan,
    arms: () => act("arms", () => source.connectArms(ARM_IDS.filter((id) => devices.arms[id].link !== "on"))),
    home: async () => {
      if (!checks.people) { setNudge((n) => n + 1); return; }
      const result = await act("home", () => source.homeArms(ARM_IDS.filter((id) => devices.arms[id].home !== "yes"), checks.people));
      if (result?.ok) await verify();
    },
    verify,
  };

  /** 點一張手臂卡：只連那一支、只讓那一支回原點。右臂先回，左臂才能回；都回了就核對。 */
  const armTap = (id) => {
    const { link, home } = devices.arms[id];
    if (busy || failures.length || (step !== "arms" && step !== "home")) return null;
    if (step === "arms") return link === "on" ? null : () => act("arms", () => source.connectArms([id]));
    if (home === "yes" || ARM_IDS.slice(0, ARM_IDS.indexOf(id)).some((one) => devices.arms[one].home !== "yes")) return null;
    return async () => {
      if (!checks.people) { setNudge((n) => n + 1); return; }
      const result = await act("home", () => source.homeArms([id], checks.people));
      if (result?.ok && ARM_IDS.every((one) => one === id || devices.arms[one].home === "yes")) await verify(); // 狀態晚一點才會送到，不能現在去看
    };
  };

  // 重做或換一次開機：從頭來
  useEffect(() => {
    if (!devices.claimed) { setChecks(NONE); setStarted(false); }
  }, [devices.claimed, devices.session]);
  useEffect(() => { if (!active && !devices.claimed) { setChecks(NONE); setStarted(false); } }, [active, devices.claimed]);
  // 連好之後才斷線或停住：之前的確認都不算
  const lost = armLost(devices), broken = passed && connectionBroken(devices);
  useEffect(() => { if (lost) { setRestart(true); setChecks(NONE); } }, [lost]);
  useEffect(() => { if (broken) { setChecks(NONE); setAskClear(true); } }, [broken]);

  const watching = step === "checks" && !started && !quick;
  const beat = passed ? "done" : watching ? "watch" : step === "verify" || working === "verify" ? "measure" : "do";
  return {
    step, beat, busy, working, failures, checks, nudge, watching, noAnswer,
    askClear: step === "home" && askClear && working !== "home",
    needClear: step === "home" && !checks.people && working !== "home",
    start: () => setStarted(true),
    /** 重新掃描：從現場四項開始。真的按下掃描之前，手臂都還連著。 */
    force: () => { setRestart(true); setChecks(NONE); },
    /** 還沒掃描就關掉：當作沒按過。 */
    cancel: () => { if (!lock.current && passed) setRestart(false); },
    toggle: (id) => { if (!lock.current) setChecks((old) => ({ ...old, [id]: !old[id] })); },
    run: () => run[step]?.(),
    armTap,
  };
}
