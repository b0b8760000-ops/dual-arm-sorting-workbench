// 第 2 關「手動」：一支一支核對。三個方向 → 吸盤 → 回原點。每做完一項就存。
import { useEffect, useRef, useState } from "react";
import { DEFAULT_DIRECTIONS, dirVector, observe } from "../arm/rules.js";
import { ARM_IDS, connectionReady, isBusy } from "../data/contract.js";
import { stepMark } from "./progress.js";
import { CHECK_PARTS } from "./steps.js";

export const CHECK_STEP = 10; // mm；看得出來，又不會走遠
const SPEED = 20;
const isAxis = (part) => part === "X" || part === "Y" || part === "Z";

export function useCheck({ source, devices, progress, active, onStep, onNeedConnection }) {
  const [picked, setPicked] = useState("right");
  // idle 還沒走；look 走完了，看方向；pick 不一樣，選實際往哪；held 吸了，有沒有吸住；empty 關了，有沒有放開
  const [phase, setPhase] = useState("idle");
  const [people, setPeople] = useState(false);
  const [air, setAir] = useState(false);
  const [guess, setGuess] = useState({});
  const [went, setWent] = useState(null); // 走了幾 mm
  const [note, setNote] = useState(null);
  const [nudge, setNudge] = useState(0);
  const [want, setWant] = useState(null); // 點卡片指定的那一項；做完就回到照順序
  const lock = useRef(false);

  const done = (arm, part) => stepMark(progress, "manual", `${arm}.${part}`) === "done";
  const todo = (arm) => CHECK_PARTS.find((part) => !done(arm, part)) || null;
  // 這支做完就自動換另一支
  const arm = todo(picked) ? picked : ARM_IDS.find(todo) || picked;
  const part = todo(arm) && (want || todo(arm));
  const saved = progress.stages.manual.data?.directions || {};
  const map = { ...DEFAULT_DIRECTIONS[arm], ...saved[arm], ...guess[arm] };
  const ready = connectionReady(devices), busy = isBusy(devices);

  const restart = () => { setPhase("idle"); setPeople(false); setAir(false); setWent(null); setNote(null); setWant(null); };
  useEffect(restart, [arm, active]);
  useEffect(() => { if (!ready && !busy) restart(); }, [ready, busy]);
  useEffect(() => { if (progress.stages.manual.status !== "passed" && !Object.keys(progress.stages.manual.steps).length) { setGuess({}); setPicked("right"); } }, [progress.stages.manual.status, progress.stages.manual.steps]);

  async function act(sure, make) {
    if (lock.current || busy || devices.dynamic) return null;
    if (!ready) { onNeedConnection(); return null; }
    if (!sure) { setNudge((n) => n + 1); return null; }
    lock.current = true;
    setNote(null);
    try {
      const result = await make();
      if (!result.ok && !result.cancelled) setNote(result.failures[0]);
      return result;
    } catch (error) {
      console.error(error);
      setNote({ code: "no-answer" });
      setPeople(false); setAir(false);
      return null;
    } finally {
      lock.current = false;
    }
  }
  const save = (name, data) => { onStep(`${arm}.${name}`, data); setPhase("idle"); setWent(null); setWant(null); };

  /** 使用者看到手臂往 seen（世界方向）走。 */
  function look(seen) {
    const { map: next, sure } = observe(map, part, map[part], seen);
    setGuess((old) => ({ ...old, [arm]: { X: next.X, Y: next.Y, Z: next.Z } }));
    save(sure, { directions: { ...saved, [arm]: { ...saved[arm], [sure]: next[sure] } } });
  }
  const blow = (action, next) => act(air || action === "off", () => source.suction({ arm, action, confirmed: air })).then((result) => { if (result?.ok) setPhase(next); });
  const goHome = () => act(people, () => source.homeArms([arm], people));
  const actions = {
    walk: async (axis = part) => {
      const result = await act(people, () => source.jog({ arm, dir: map[axis], step: CHECK_STEP, speed: SPEED, confirmed: people }));
      if (!result?.ok) return;
      const { before: a, after: b } = result;
      setWent(Math.hypot(b.x - a.x, b.y - a.y, b.z - a.z));
      setPhase("look");
    },
    same: () => look(`+${part}`),
    differ: () => setPhase("pick"),
    look,
    on: () => blow("on", "held"),
    off: () => blow("off", "empty"),
    held: () => setPhase("release"),
    notHeld: () => blow("off", "idle"),
    released: () => save("suction"),
    stillOn: () => blow("blow", "empty"),
    home: async () => { const result = await goHome(); if (result?.ok) save("home"); },
    back: async () => { const result = await goHome(); if (result?.ok) setPhase("idle"); },
  };

  /** 點卡片：直接做那一項。有問題還沒回答時不動。 */
  const canTap = (name) => !busy && (phase === "idle" || (phase === "release" && name === "suction"));
  const tap = (name) => {
    if (lock.current || !canTap(name)) return;
    if (phase === "release") { actions.off(); return; }
    setWant(name);
    if (isAxis(name)) actions.walk(name); else if (name === "suction") actions.on(); else actions.home();
  };

  const options = !isAxis(part) ? [] : (part === "Z" ? ["+Z", "-Z"] : ["+X", "-X", "+Y", "-Y"]).filter((key) => key !== `+${part}`);
  const shown = phase === "pick" ? options : isAxis(part) && ready ? [`+${part}`] : [];
  const gizmo = active && shown.length
    ? { arm, dirs: shown.map((key) => ({ key, v: dirVector(arm, "world", key) })), pick: phase === "pick" ? null : `+${part}`, tone: "pick", pickable: phase === "pick" } : null;

  return {
    arm, part, phase, went, note, nudge, options, ready, busy, actions, gizmo, tap, canTap,
    setArm: (id) => { if (!lock.current && !busy && todo(id)) setPicked(id); },
    marks: (id) => CHECK_PARTS.map((name) => ({ part: name, done: done(id, name) })),
    needPeople: part !== "suction" && !people && phase !== "look" && phase !== "pick",
    needAir: part === "suction" && !air,
    people, air, togglePeople: () => setPeople(!people), toggleAir: () => setAir(!air),
    stuck: note?.code === "out-of-range" || note?.code === "unreachable",
  };
}
