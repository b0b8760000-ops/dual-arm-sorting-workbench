// 手動卡：選了什麼、會走到哪裡、能不能送。送出後鎖住，做完才能再按；不排隊。
import { useEffect, useRef, useState } from "react";
import { INNER, shownY } from "../scene/layout.js";
import { badSpeed, badStep, dirVector, drawnFrame, planJog, planJoint, planPose, planTo, SPEED, STEP, toArm, toRaw, toWorld } from "../arm/rules.js";
import { tipOf } from "../arm/kinematics.js";
import { connectionReady, isBusy } from "../data/contract.js";
import { armReady, worldDirections } from "./progress.js";

const DIRS = ["+X", "-X", "+Y", "-Y", "+Z", "-Z"];
const number = (value) => (String(value).trim() === "" ? NaN : Number(value));

export function useManual({ source, devices, progress, open, onNeedConnection }) {
  const [arm, setArmId] = useState("right");
  const [tab, setTab] = useState("move"); // move | suction | joints | xyz
  const [frame, setFrameId] = useState("arm"); // arm 手臂方向 | world 世界方向
  const [step, setStep] = useState(STEP.start);
  const [turn, setTurn] = useState(STEP.start);
  const [speed, setSpeed] = useState(SPEED.start);
  const [dir, setDir] = useState(null);
  const [peek, setPeek] = useState(null); // 滑鼠停在哪個方向鍵：3D 的箭頭一起亮
  const [joint, setJoint] = useState(null); // { index, sign }
  const [whole, setWhole] = useState(false); // 關節：false 一次一軸、true 六軸一起送
  const [draft, setDraft] = useState(null); // 六軸（字串或數字）
  const [target, setTarget] = useState(null); // 世界座標（字串或數字）
  const [seen, setSeen] = useState(false); // 看過預覽才能送
  const [sure, setSure] = useState({ move: false, suction: false });
  const [nudge, setNudge] = useState(0);
  const [note, setNote] = useState(null); // 被退回的原因
  const lock = useRef(false);

  const row = devices.arms[arm];
  const ready = connectionReady(devices), busy = isBusy(devices), running = Boolean(devices.dynamic);
  const frame3 = devices.frames?.[arm] || drawnFrame(arm); // 這一組的校正換算；裡面的 Y 是程式的，畫面上的從鐵邊內側量
  const map = worldDirections(progress, arm), world = frame === "world" && Boolean(map);
  const canXyz = armReady(progress, arm);
  const unsure = () => setSure({ move: false, suction: false });

  // 收起、斷線、停在半路：之前的確認都不算
  useEffect(() => { if (!open || !ready && !busy) unsure(); }, [open, ready, busy]);
  useEffect(() => { if (!open) { setNote(null); setSeen(false); } }, [open]);
  // 換組後方向可能沒了
  useEffect(() => { if (!map) { setFrameId("arm"); setDir(null); } }, [map]);

  const setArm = (id) => {
    if (id === arm || lock.current) return;
    setArmId(id); setDir(null); setJoint(null); setDraft(null); setTarget(null); setSeen(false); setNote(null);
    if (!worldDirections(progress, id)) setFrameId("arm");
    unsure();
  };
  const setFrame = (id) => {
    if (id === frame) return;
    if (id === "world" && !map) { setNote({ code: "no-world" }); setNudge((n) => n + 1); return; }
    setFrameId(id); setDir(null); setNote(null);
    setSure((old) => ({ ...old, move: false }));
  };

  // ---- 會走到哪裡 ----
  const pose = row.pose, at = row.xyz || tipOf(pose);
  const here = toWorld(frame3, at), shownTarget = target || { ...here, y: shownY(here.y) };
  const shownDraft = draft || pose.map((value) => Math.round(value * 10) / 10);
  const world3 = { x: number(shownTarget.x), y: number(shownTarget.y) + INNER, z: number(shownTarget.z) }, robot = toArm(frame3, world3);
  let plan = null, job = null;
  if (tab === "move" && dir) {
    const raw = world ? toRaw(map, dir) : dir;
    plan = planJog(arm, pose, raw, number(step));
    job = () => source.jog({ arm, dir: raw, step: number(step), speed: number(speed), confirmed: sure.move });
  } else if (tab === "joints" && !whole && joint) {
    plan = badStep(number(turn), "°") || planJoint(arm, pose, joint.index, number(turn) * joint.sign);
    job = () => source.jogJoint({ arm, joint: joint.index, step: number(turn) * joint.sign, speed: number(speed), confirmed: sure.move });
  } else if (tab === "joints" && whole) {
    const next = shownDraft.map(number);
    plan = planPose(arm, next);
    job = () => source.movePose({ arm, pose: next, speed: number(speed), confirmed: sure.move });
  } else if (tab === "xyz" && canXyz) {
    plan = world3.z < 0 ? { ok: false, code: "touching" } : planTo(arm, pose, robot);
    job = () => source.moveTo({ arm, world: world3, speed: number(speed), confirmed: sure.move });
  }
  if (plan) plan = badSpeed(number(speed)) || plan;
  const problem = ready && plan && !plan.ok ? plan : null;

  /** 送出一個動作。沒連好就先補連線；沒確認就提醒，不會自己代勾。 */
  async function send(kind, make, free = false) {
    if (running || lock.current || busy) return null;
    if (free ? row.link !== "on" : !ready) { onNeedConnection(); return null; }
    if (!free && !sure[kind]) { setNudge((n) => n + 1); return null; }
    lock.current = true;
    setNote(null);
    try {
      const result = await make();
      if (!result.ok && !result.cancelled) { setNote(result.failures[0]); if (result.failures[0].code === "move-failed") unsure(); }
      return result;
    } catch (error) {
      console.error(error);
      setNote({ code: "no-answer" });
      unsure();
      return null;
    } finally {
      lock.current = false;
    }
  }
  async function go() {
    if (problem || !job) { if (ready) setNudge((n) => n + 1); else onNeedConnection(); return; }
    if (tab === "xyz" && !seen) { if (!ready) onNeedConnection(); else setSeen(true); return; }
    const result = await send("move", job);
    if (result?.ok && tab === "joints" && whole) setDraft(null);
    if (result?.ok && tab === "xyz") { setTarget(null); setSeen(false); }
  }

  const gizmo = open && tab === "move" && !running
    ? { arm, dirs: DIRS.map((key) => ({ key, v: dirVector(arm, world ? "world" : "arm", key) })), pick: peek || dir, tone: problem ? "bad" : "pick", pickable: !busy } : null;
  const ghost = open && ready && !busy && plan?.ok && ((tab === "joints" && whole && draft) || (tab === "xyz" && seen)) ? { arm, pose: plan.to } : null;

  return {
    arm, setArm, tab, setTab: (id) => { setTab(id); setNote(null); setSeen(false); },
    frame: world ? "world" : "arm", setFrame, hasWorld: Boolean(map),
    step, setStep, turn, setTurn, speed, setSpeed,
    dir, setDir: (key) => { if (!lock.current) { setDir(key); setNote(null); } },
    peek: setPeek, joint, setJoint: (index, sign) => { setJoint({ index, sign }); setNote(null); },
    whole, setWhole: (value) => { setWhole(value); setDraft(null); setNote(null); setSure((old) => ({ ...old, move: false })); },
    draft: shownDraft, edited: Boolean(draft), setDraft: (index, value) => { setDraft(shownDraft.map((old, i) => (i === index ? value : old))); setNote(null); }, readPose: () => { setDraft(null); setNote(null); },
    target: shownTarget, setTarget: (key, value) => { setTarget({ ...shownTarget, [key]: value }); setSeen(false); setNote(null); }, robot, seen, canXyz, rough: !frame3.own,
    sure, toggle: (kind) => setSure((old) => ({ ...old, [kind]: !old[kind] })), nudge,
    note, problem, row, at, ready, busy, running, go,
    home: () => send("move", () => source.homeArms([arm], sure.move)),
    suction: (action) => send("suction", () => source.suction({ arm, action, confirmed: sure.suction }), action === "off"), // 關吸盤隨時能按：不必先確認、也不必先回原點
    gizmo, ghost,
  };
}
