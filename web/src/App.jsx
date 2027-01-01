import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState, useSyncExternalStore } from "react";
import { AlertTriangle, ArrowLeft, ArrowRight, Cable, Camera, Check, CircleCheck, CircleDot, CircleOff, FolderInput, House, Info, LoaderCircle, MonitorPlay, Moon, Move3d, OctagonAlert, Play, RefreshCw, RotateCcw, ScanLine, SkipForward, Square, Sun, Wind, X } from "lucide-react";
import { ARM_IDS, CAMERA_IDS, camerasReady, connectionBroken, connectionReady, isBusy } from "./data/contract.js";
import { activeGroup, canOperate, canReuse, firstOpen, loadable, missingBefore, progressReducer, showUnlocked, stepsDone } from "./flow/progress.js";
import { isOptional, SHOW_ID, STAGE_IDS, stageIndex, stageOf } from "./flow/stages.js";
import { useArmStage } from "./flow/use-arm.js";
import { useCameraStage } from "./flow/use-camera.js";
import { useCheck } from "./flow/use-check.js";
import { useConnect } from "./flow/use-connect.js";
import { extraNow, settingsOf, sidesOf, useDynamicStage } from "./flow/use-dynamic.js";
import { useFeed } from "./flow/use-feed.js";
import { useManual } from "./flow/use-manual.js";
import { useStaticStage } from "./flow/use-static.js";
import { useTimingStage } from "./flow/use-timing.js";
import { useVisionStage } from "./flow/use-vision.js";
import { ArmCards, armPlan } from "./ui/ArmStage.jsx";
import { CameraStage } from "./ui/CameraStage.jsx";
import { MainButton, SideButton } from "./ui/Card.jsx";
import { ConnectCards } from "./ui/ConnectCards.jsx";
import { DynamicCards, dynamicPlan } from "./ui/DynamicStage.jsx";
import { Errors } from "./ui/Errors.jsx";
import { FakePanel } from "./ui/FakePanel.jsx";
import { Groups } from "./ui/Groups.jsx";
import { ArmIcon, STAGE_ICONS } from "./ui/icons.jsx";
import { AdjustTool, RUN_WAYS } from "./ui/AdjustTool.jsx";
import { ManualTool, Readout } from "./ui/ManualTool.jsx";
import { Path } from "./ui/Path.jsx";
import { Pips } from "./ui/Pips.jsx";
import { Scene } from "./ui/Scene.jsx";
import { LaunchCards, openShow } from "./ui/ShowLaunch.jsx";
import { CheckCards, MissingCards, StepCards } from "./ui/StageCards.jsx";
import { StaticCards, staticPlan } from "./ui/StaticStage.jsx";
import { TimingStage } from "./ui/TimingStage.jsx";
import { CameraTool, ConnectTool, ToolBar } from "./ui/Tools.jsx";
import { useCalm } from "./ui/use-calm.js";
import { VisionStage } from "./ui/VisionStage.jsx";
import { DeviceCard } from "./ui/DeviceCard.jsx";
import { TuneCard } from "./ui/TuneCard.jsx";
import { WriteCard } from "./ui/WriteCard.jsx";
import { BEATS, DEVICE_NAMES, DIR_WORDS, FAILS, ORIGIN_WORD, reason } from "./ui/words.js";

const DEVICE_KEYS = ["camera.main", "camera.left", "camera.right", "arm.right", "arm.left"];

/** 設備狀態 → 3D 上每一個零件的樣子。 */
function deviceModes(devices) {
  const modes = {};
  for (const id of CAMERA_IDS) modes[`camera.${id}`] = { idle: "off", busy: "busy", ok: "on", fail: "fail" }[devices.cameras[id].state];
  for (const id of ARM_IDS) {
    const { link, home } = devices.arms[id];
    modes[`arm.${id}`] = link === "fail" || link === "lost" || home === "fail" ? "fail" : link === "busy" ? "busy" : link === "on" ? "on" : "off";
  }
  return modes;
}

function Dot({ device, mode, checked, refs }) {
  const Icon = mode === "fail" ? X : checked ? Check : mode === "busy" ? LoaderCircle : device.startsWith("camera") ? Camera : ArmIcon;
  return (
    <span className={`dot ${checked ? "checked" : mode}`} ref={(node) => { refs.current[device] = node; }}>
      <Icon size={17} strokeWidth={mode === "fail" || checked ? 3.4 : 2.2} className={mode === "busy" && !checked ? "spin" : ""} />
      {mode === "fail" && <b>{DEVICE_NAMES[device]}</b>}
    </span>
  );
}

/** 連線流程（第 1 關與重新連線共用）的主按鈕。 */
function connectMain(connect) {
  const failure = connect.failures[0], confirmed = Object.values(connect.checks).filter(Boolean).length;
  let main;
  if (connect.watching) return { label: "開始連線", icon: Play, onClick: connect.start };
  if (connect.working === "claim") main = { label: "準備中", busy: true };
  else if (connect.working === "verify") main = { label: "核對中", busy: true };
  else if (connect.busy) main = { label: { cameras: "掃描中", arms: "連線中", home: "回原點中" }[connect.step] || "核對中", busy: true };
  else if (connect.step === "checks") main = confirmed < 4 ? { label: `確認 ${confirmed}/4`, icon: CircleCheck, wait: true } : { label: "掃描鏡頭", icon: ScanLine };
  else if (failure) main = { label: FAILS[failure.code].retry, icon: RotateCcw, wait: connect.needClear };
  else main = { cameras: { label: "掃描鏡頭", icon: ScanLine }, arms: { label: "接手臂", icon: ArmIcon }, home: { label: "回原點", icon: ArmIcon, wait: connect.needClear }, verify: { label: "核對", icon: CircleCheck }, done: { label: "核對中", busy: true } }[connect.step];
  return { onClick: connect.run, ...main };
}

/** 第 2 關的主按鈕與旁邊的按鈕。 */
function checkMain(check) {
  const { phase, part, actions, needPeople, needAir } = check;
  if (check.busy) return [{ label: part === "suction" ? "等一下" : part === "home" ? "回原點中" : "移動中", busy: true }];
  if (check.stuck) return [{ label: "先回原點", icon: House, onClick: actions.back, wait: !check.people }];
  if (phase === "look") return [{ label: "和箭頭一樣", icon: Check, onClick: actions.same }, { label: "不一樣", icon: X, onClick: actions.differ }];
  if (phase === "pick") return [{ label: "再走一次", icon: RotateCcw, onClick: () => actions.walk() }];
  if (phase === "held") return [{ label: "吸住了", icon: Check, onClick: actions.held }, { label: "沒吸住", icon: X, onClick: actions.notHeld }];
  if (phase === "release") return [{ label: "關吸盤", icon: CircleOff, onClick: actions.off }];
  if (phase === "empty") return [{ label: "放開了", icon: Check, onClick: actions.released }, { label: "沒放開，吹氣", icon: Wind, onClick: actions.stillOn }];
  if (part === "suction") return [{ label: "開吸盤", icon: CircleDot, onClick: actions.on, wait: needAir }];
  if (part === "home") return [{ label: "回原點", icon: House, onClick: actions.home, wait: needPeople }];
  if (part) return [{ label: "走一步", icon: Move3d, onClick: () => actions.walk(), wait: needPeople }];
  return [{ label: "核對中", busy: true }];
}

const BEGIN = { manual: "開始核對", camera: "開始對鏡頭", arm: "開始對點", static: "開始試夾", vision: "開始辨識", timing: "開始測速", dynamic: "開始對準" };
const FRESH_DEMO = { run: 0, shown: true, ended: false };

export function App({ source, initial }) {
  const [progress, dispatch] = useReducer(progressReducer, initial);
  const devices = useSyncExternalStore(source.subscribe, source.getState);
  const calm = useCalm();
  const [tool, setTool] = useState(null); // connect | manual | camera
  const [camera, setCamera] = useState("main");
  // 重新連線卡：null 或 { back: 做完要打開回去的工具 }
  const [again, setAgain] = useState(() => (initial.stages.connect.status === "recheck" && !["connect", SHOW_ID].includes(initial.current) ? { back: null } : null));
  const [demo, setDemo] = useState(FRESH_DEMO);
  const [started, setStarted] = useState({}); // 哪幾關按過「開始」
  const [checking, setChecking] = useState(null); // 沿用上次：快速核對中的關
  const [way, setWay] = useState("live"); // 展示頁怎麼跑：只看、空跑、實吸
  const [pair, setPair] = useState(false); // 右臂雙道
  const [tuning, setTuning] = useState(false); // 運轉設定的卡
  const [groups, setGroups] = useState(null); // 左上角「校正」：null 關著、use 換組、load 載入測過的
  const [wiring, setWiring] = useState(false); // 認設備的卡
  const [dark, setDark] = useState(() => document.documentElement.dataset.theme === "dark");
  const flipTheme = () => { const next = !dark; setDark(next); document.documentElement.dataset.theme = next ? "dark" : "light"; try { localStorage.setItem("v4-theme", next ? "dark" : "light"); } catch { /* 記不住也沒關係 */ } };
  const [lacking, setLacking] = useState(false); // 動態：列出前面還缺哪幾關
  const [people, setPeople] = useState(false), [turning, setTurning] = useState(false), [nudge, setNudge] = useState(0); // 展示運轉啟動前的確認
  const [problem, setProblem] = useState(null);
  const [toast, setToast] = useState("");

  useEffect(() => { source.saveProgress(progress); }, [source, progress]);

  const { current } = progress;
  const isShow = current === SHOW_ID, isConnect = current === "connect", isCheck = current === "manual", isDynamic = current === "dynamic";
  const stage = stageOf(current);
  const row = isShow ? null : progress.stages[current];
  const passed = row?.status === "passed", skipped = row?.status === "skipped", connected = progress.stages.connect.status === "passed";
  const next = STAGE_IDS[stageIndex(current) + 1];
  const running = devices.dynamic, busy = isBusy(devices), starting = devices.task === "start" && !running; // 載入辨識要幾秒
  const live = useFeed(source.readShow, isShow || isDynamic || Boolean(running)); // 和展示網讀同一份運轉資料
  useEffect(() => { if (!running && problem?.code === "end-timeout") setProblem(null); }, [running, problem]); // 真的停好了，「可能還在動」就收掉

  const replay = () => setDemo((old) => ({ run: old.run + 1, shown: true, ended: false }));
  const go = useCallback((id) => {
    dispatch({ type: "go", id });
    setTool(null); setLacking(false); setPeople(false); setProblem(null); setChecking(null); setToast("");
    setDemo((old) => ({ run: old.run + 1, shown: true, ended: false }));
  }, []);
  useEffect(() => {
    if (!toast) return undefined;
    const timer = setTimeout(() => setToast(""), 3200);
    return () => clearTimeout(timer);
  }, [toast]);

  // ---- 連線：第 1 關自己做；在別的關斷線或重開，就在原地跳「重新連線」----
  const connect = useConnect({ source, devices, active: isConnect || Boolean(again), quick: Boolean(again), passed: connected,
    onBreak: () => dispatch({ type: "disconnect" }),
    onPass: () => {
      dispatch({ type: "pass", id: "connect", result: "已連線", at: Date.now(), session: source.getState().session });
      if (again) { setToast("連好了，接著做"); setTool((old) => old || again.back); setAgain(null); }
    } });
  const reconnect = (back = null) => { setTool(null); if (!isConnect) setAgain({ back }); };
  const rescan = () => { if (isConnect && connected) redo(); else { connect.force(); reconnect(tool === "camera" ? "camera" : null); } };
  const broken = connected && (progress.session !== devices.session || connectionBroken(devices));
  useEffect(() => {
    if (!broken) return;
    setToast("");
    dispatch({ type: "disconnect" });
    setPeople(false);
    if (!isConnect && !(isShow && progress.stages.dynamic.status !== "passed")) { setAgain((old) => old || { back: tool === "manual" ? "manual" : null }); setTool(null); }
  }, [broken]);

  // ---- 手動卡、第 2 關 ----
  const manual = useManual({ source, devices, progress, open: tool === "manual", onNeedConnection: () => reconnect("manual") });
  // 過了就不算「開始過」：之後變黃時，要能先選「沿用上次」。
  useEffect(() => { setStarted((old) => { const left = Object.fromEntries(Object.entries(old).filter(([id]) => progress.stages[id]?.status !== "passed")); return Object.keys(left).length === Object.keys(old).length ? old : left; }); }, [progress.stages]);
  const begun = (id) => {
    const { status, steps, data } = progress.stages[id];
    return Boolean(started[id]) || Object.keys(steps).length > 0 || (status === "todo" && Boolean(data)); // 第 5 關：夾過一次就算開始了
  };
  const working = !isShow && !isConnect && !passed && !skipped && begun(current);
  const check = useCheck({ source, devices, progress, active: isCheck && working && !tool && !again, onNeedConnection: () => reconnect(),
    onStep: (step, data) => dispatch({ type: "step", id: "manual", step, data }) });

  // ---- 第 3～8 關 ----
  const quick = checking === current && ["camera", "arm", "static", "vision", "timing", "dynamic"].includes(current);
  const flowOptions = (id) => ({ source, devices, progress, active: current === id && (working || quick) && !again, away: Boolean(tool), quick: quick && current === id, onNeedConnection: () => reconnect(),
    onStep: (step, data) => dispatch({ type: "step", id, step, data }), onNote: (data) => dispatch({ type: "note", id, data }), onUndo: (steps) => dispatch({ type: "undo", id, steps }), onError: (key, error) => dispatch({ type: "error", id, key, error }),
    onQuick: (unchecked) => { setChecking(null); dispatch({ type: "pass", id, mode: "reuse", unchecked }); }, onRedo: () => { setChecking(null); redo(); },
    onRedoPart: (keep, unchecked) => redoPart(id, keep, unchecked),
    onVerify: () => { dispatch({ type: "verify" }); setStarted((old) => ({ ...old, camera: false })); go("camera"); } });
  const flows = { camera: useCameraStage(flowOptions("camera")), arm: useArmStage(flowOptions("arm")), static: useStaticStage(flowOptions("static")), vision: useVisionStage(flowOptions("vision")),
    timing: useTimingStage(flowOptions("timing")), dynamic: useDynamicStage({ ...flowOptions("dynamic"), live, onLacking: () => setLacking(true) }) };
  const flow = (working || quick) && !again ? flows[current] || null : null;
  // 真鏡頭一次只開一台：做到哪一台就換到哪一台，平常看主鏡頭。放大看的那張卡自己會換
  const watched = tool === "camera" ? null : current === "camera" && flow?.camera ? flow.camera : current === "static" && flow?.arm ? flow.arm : "main";
  const canWatch = Boolean(watched) && !running && !starting && connected && devices.cameras[watched].state === "ok" && devices.cameras[watched].live === false;
  useEffect(() => {
    if (!canWatch) return undefined;
    const timer = setTimeout(() => source.viewCamera(watched).catch(console.error), 300);
    return () => clearTimeout(timer);
  }, [canWatch, watched]);

  // 每一步都真的做完：停一下讓人看到，再標通過
  const complete = working && stepsDone(progress, current) && canOperate(progress, current);
  useEffect(() => {
    if (!complete) return undefined;
    const timer = setTimeout(() => dispatch({ type: "pass", id: current, result: "通過", at: Date.now() }), 700);
    return () => clearTimeout(timer);
  }, [complete, current]);

  // ---- 其他關的動作：按下去才檢查，缺什麼就在原地補 ----
  const begin = () => { setStarted((old) => ({ ...old, [current]: true })); setDemo((old) => ({ ...old, shown: false })); };
  const has = (need) => (need === "cameras" ? devices.claimed && camerasReady(devices) : connectionReady(devices));
  const ask = async (job) => {
    setProblem(null);
    const result = await job().catch((error) => { console.error(error); return { ok: false, failures: [{ code: "no-answer" }] }; });
    if (!result.ok && !result.cancelled) setProblem(result.failures[0]);
    return result;
  };
  const redo = async () => {
    if (running) { setToast("先結束運轉"); return; }
    if (isConnect) { const result = await ask(source.release); if (!result.ok) return; }
    if (!isConnect && activeGroup(progress).verified) setToast("開了新的一組，原來的沒動");
    dispatch({ type: "redo", id: current });
    if (isConnect) replay(); else begin(); // 已經選了重做，就直接開始
  };
  /** 快速核對有沒過的：核對過的留著，只重做其他的。 */
  const redoPart = (id, keep, unchecked) => {
    if (running) { setToast("先結束運轉"); return; }
    if (activeGroup(progress).verified) setToast("開了新的一組，原來的沒動");
    setChecking(null);
    dispatch({ type: "redo-part", id, keep, unchecked });
    begin();
  };
  /** 載入別組測過的：停在這一關，做到一半的不算；接著就是「沿用上次」的快速核對。 */
  const load = (from, picked, trust = false) => {
    if (busy || running) return;
    const ids = loadable(progress, from).filter((id) => picked.includes(id));
    if (!ids.length) return;
    dispatch({ type: "load", from, ids, trust });
    setStarted((old) => Object.fromEntries(Object.entries(old).filter(([id]) => !ids.includes(id))));
    setGroups(null); setChecking(null); setLacking(false); setProblem(null); if (!trust) { setToast("載入好了，照順序核對"); replay(); return; }
    const after = progressReducer(progress, { type: "load", from, ids, trust });
    go(connected ? firstOpen(after) || SHOW_ID : "connect");
    setToast(connected ? "載入好了，沒有核對" : "載入好了，先連線");
  };
  const reuse = async () => {
    if (checking) return;
    if (running) { setToast("先結束運轉"); return; }
    const before = missingBefore(progress, current).find((id) => id !== "connect");
    if (before) { setToast(`先過「${stageOf(before).name}」，才能沿用`); return; } // 前面沒過就核對也不算
    if (["camera", "vision"].includes(current) ? !has("cameras") : !has("arms")) { reconnect(); return; }
    setChecking(current);
    if (flows[current]) { setDemo((old) => ({ ...old, shown: false })); return; }
    const result = await ask(() => source.quickCheck(current));
    setChecking(null);
    if (result.ok) dispatch({ type: "pass", id: current, mode: "reuse" });
  };
  /** 可以不做的關：略過就往下走，之後想做再回來。 */
  const skip = () => {
    if (busy) { setToast("先等這個動作做完"); return; }
    dispatch({ type: "skip", id: current }); setStarted((old) => ({ ...old, [current]: false }));
    go(next); setToast(`略過「${stage.name}」，要做再回來`);
  };
  /** 調設定前：驗證過的組先複製一份，並等它存進後端。 */
  const forked = useRef(null);
  const fork = async () => {
    if (!activeGroup(progress).verified) return;
    dispatch({ type: "fork" });
    await new Promise((done) => setTimeout(done, 60)); // 讓新的一組先送去存；下一個指令會等它存好
    forked.current = true;
  };
  const unskip = () => { dispatch({ type: "unskip", id: current }); if (!row.last) begin(); };
  /** 還原成上一份設定。做成回傳 null、按了先不要回傳 undefined、不行回傳原因。 */
  const restore = async () => {
    try {
      const got = await source.restoreConfig();
      if (got.cancelled) return undefined;
      if (!got.ok) return got.failures[0];
      dispatch({ type: "restored", stages: got.stages }); setChecking(null); setStarted({}); setToast("還原好了");
      return null;
    } catch (error) { console.error(error); return { code: "no-answer" }; }
  };
  /** 「調整」裡改提前量、左右：馬上存；運轉中下一件就用。驗證過的組先複製一份，運轉中不能換組所以不給改。 */
  const changeLead = async ({ lead, side, extra }) => {
    if (running && activeGroup(progress).verified) return { ok: false };
    await fork();
    dispatch({ type: "lead", lead, side, extra });
    if (forked.current) { forked.current = null; setToast("開了新的一組，原來的沒動"); }
    return running ? source.setLead({ lead, side, extra }) : { ok: true };
  };
  const changeModel = async (id) => {
    if (!has("cameras")) return { ok: false, failures: [{ code: "not-ready" }] };
    await fork();
    const got = await source.useModel({ id });
    if (got.ok) dispatch({ type: "model", model: id });
    if (forked.current) { forked.current = null; setToast("開了新的一組，原來的沒動"); }
    return got;
  };
  /** 展示用的運轉：要第 8 關過了，用這一組存的帶速與提前量。 */
  const startShow = async () => {
    if (!has("arms")) { reconnect(); return; }
    if (!people || !turning) { setNudge((n) => n + 1); return; }
    await ask(() => source.startDynamic({ ...RUN_WAYS[way].how, ...settingsOf(progress), side: sidesOf(progress), pair: pair && way !== "look", extra: extraNow(progress), auto: true, confirmed: people && turning, calibrated: showUnlocked(progress) }));
    setPeople(false);
  };
  const endRun = () => ask(source.endDynamic);
  /** 運轉中換模式。第 8 關照步驟跑的不能換；畫面照後端真的在跑的那一種。 */
  const nowRun = running && live.snap?.run?.id === running.run ? live.snap.run : null, canSwitch = Boolean(nowRun) && !running.ending && flow?.mine?.id !== running.run;
  const nowWay = canSwitch ? (nowRun.mode === "check" ? "look" : nowRun.live ? "live" : "dry") : way, nowPair = canSwitch && nowWay !== "look" ? Boolean(live.snap.values.pair) : pair;
  const switchRun = async (next) => {
    const got = await source.switchRun({ ...RUN_WAYS[next.way].how, pair: next.pair && next.way !== "look", extra: extraNow(progress), confirmed: next.sure === true });
    if (got.ok) { setWay(next.way); setPair(next.pair); }
    return got;
  };
  const stopStart = <SideButton icon={X} label="取消" onClick={endRun} />; // 載入辨識那幾秒也能反悔

  // ---- 3D 要呈現的樣子 ----
  const onDemo = !tool && !again && !running && demo.shown && (!demo.ended || calm.calm) && !(isConnect && !connect.watching) && !working && !quick;
  const holding = flow && isDynamic ? flow.hold : null; // 空跑完停在吸盤碰到的那一刻，給人看早晚
  const line = running ? { run: running.run, hold: null } : !tool && flow && isDynamic && flow.lingering ? { run: flow.mine.id, hold: holding } : null;
  const demoId = line ? null : isShow ? "show" : onDemo ? current : null;
  const modes = deviceModes(devices);
  const cameraRow = progress.stages.camera, measured = cameraRow.data || (cameraRow.status !== "todo" ? cameraRow.last?.data : null);
  const grown = { lanes: cameraRow.status === "passed" || Boolean(cameraRow.steps.lanes), bins: progress.stages.arm.status === "passed" || current === "static" || (current === "arm" && flow?.part === "place") };
  const connecting = again && !tool;
  const connectView = { checks: "overview", cameras: "cameras", arms: "arms", home: "arms", verify: "overview", done: "overview" }[connect.step];
  const flowing = flow && !tool ? flow : null; // 工具卡打開時，關卡的東西先收起來
  const gizmo = tool === "manual" ? manual.gizmo : isCheck && !tool && !again ? check.gizmo : null;
  const armView = tool === "manual" ? manual.arm : isCheck && working ? check.arm : null;
  const model = {
    view: tool === "camera" ? "cameras" : connecting ? connectView : armView ? `hand.${armView}` : isConnect ? connectView : flowing?.view || "overview",
    look: flowing?.look || null, work: flowing?.work || null, lanes: measured?.lanes || null,
    edge: (current === "camera" && flowing?.edge) || measured?.edge || null,
    devices: modes, grown: line ? { lanes: true, bins: true } : grown, line,
    // 斷了一支手臂時其他東西還在；重開才整個變回灰色
    colored: connected || (progress.stages.connect.status === "recheck" && progress.session === devices.session),
    arms: Object.fromEntries(ARM_IDS.map((id) => { const { pose, moving, suction } = devices.arms[id]; return [id, { to: moving?.to || pose, ms: moving?.ms || 0, suction }]; })),
    beams: (isConnect || connecting) && connect.step === "cameras" ? DEVICE_KEYS.filter((key) => modes[key] === "busy") : running ? ["camera.main"] : tool === "camera" ? [`camera.${camera}`]
      : flowing && current === "camera" && flow.camera ? [`camera.${flow.camera}`] : flowing && current === "static" && devices.task?.startsWith("find.") ? [`camera.${flow.arm}`] : flowing && ["vision", "timing"].includes(current) && flow.show ? ["camera.main"] : [],
    demoId, demoKey: demoId ? `${demoId}:${demo.run}` : null,
    gizmo, ghost: tool === "manual" ? manual.ghost : null, pickArms: tool === "manual" || (isCheck && working && !again),
  };
  const real = !source.fake && !source.sim; // 真設備：小畫面一律是真的鏡頭，不放示範的 3D
  const pipStates = Object.fromEntries(CAMERA_IDS.map((id) => [id, running ? (id === "main" ? "ok" : "idle") : demoId && !real ? "ok" : devices.cameras[id].state]));

  // ---- 量出介面蓋住哪些地方，3D 自動讓開 ----
  const scene = useRef(null), dock = useRef(null), side = useRef(null), area = useRef(null), card = useRef(null);
  const screens = useRef({}), dots = useRef({}), labels = useRef({});
  useLayoutEffect(() => {
    const measure = () => {
      if (!area.current || !dock.current || !side.current) return;
      const all = area.current.getBoundingClientRect();
      const wide = card.current?.offsetWidth || 0;
      area.current.style.setProperty("--card", `${wide}px`);
      scene.current?.setSafe({ left: side.current.offsetWidth + 28, right: wide ? wide + 84 : 76, top: 62, bottom: all.bottom - dock.current.getBoundingClientRect().top + 14 });
    };
    measure();
    const observer = new ResizeObserver(measure);
    [area, dock, side, card].forEach((item) => item.current && observer.observe(item.current));
    return () => observer.disconnect();
  }, [tool, isShow, Boolean(flowing), flowing?.step]);
  useLayoutEffect(() => { scene.current?.setPips({ ...screens.current }); });
  useLayoutEffect(() => { scene.current?.setFeed(live.feed); }, [live.feed]);
  const onScreen = useCallback((element) => scene.current?.setBig(element ? { id: camera, element } : null), [camera]);
  const showBig = useCallback((id, element) => scene.current?.setBig(element ? { id, element } : null), []);
  const showLoupe = useCallback((next) => scene.current?.setLoupe(next), []);
  const tags = useRef({}), tagged = (flowing && !demoId && !flowing.look && flowing.crosses) || []; // 靠近看的時候編號會擋住十字
  useLayoutEffect(() => { scene.current?.setMarks(Object.fromEntries(tagged.map((one) => [one.key, tags.current[one.key]]))); });
  const showDots = (connecting || (isConnect && !tool && !connect.watching)) && connect.step !== "checks" && connect.step !== "done";
  useLayoutEffect(() => { scene.current?.setDots(showDots ? { ...dots.current } : {}); });
  useLayoutEffect(() => { scene.current?.setLabels(gizmo ? { ...labels.current } : {}); });

  const onDemoEnd = useCallback(() => setDemo((old) => ({ ...old, ended: true })), []);
  const onPickDir = (key) => (tool === "manual" ? manual.setDir(key) : check.actions.look(key));
  const onPickArm = (id) => (tool === "manual" ? manual.setArm(id) : check.setArm(id));

  // 帶速、速度、高度：帶速量過、沒在運轉也沒做到一半時可以調；從右側「調整」進去
  const timed = progress.stages.timing, tuneBelt = (timed.data || timed.last?.data)?.belt?.speed ?? null;
  const canTune = Boolean(source.getTune) && !running && !starting && !busy && !flow?.step && !checking && timed.status === "passed" && tuneBelt !== null && canOperate(progress, "dynamic");

  // 載入測過的：還沒開始的那一關，別組有得載入才出現
  const canLoad = !isShow && !row.last && progress.groups.some((one) => loadable(progress, one.id).includes(current));

  // 認設備：只在第 1 關、沒在忙的時候
  const canWire = Boolean(source.listDevices) && isConnect && !running && !busy && !tool && !again;

  // ---- 下方：一次只有一組卡、一個主按鈕 ----
  let main = null, extra = null, cards = null, warn = null;
  const danger = <p className="warn"><OctagonAlert size={18} />手臂會動，有危險按<b>實體急停</b></p>;
  const stopped = running && live.view?.issues.find((one) => one.arm);
  const trouble = stopped ? `${DEVICE_NAMES[`arm.${stopped.arm}`]}停住了：按結束，再重新連線` : running && live.broken ? "資料中斷：等它回來，或按結束" : null;
  const runTrouble = trouble && <p className="why float" role="alert"><AlertTriangle size={18} />{trouble}</p>;
  if (tool) {
    if (tool === "manual") cards = <Readout m={manual} />;
    if (tool === "adjust" && running) main = running.ending ? { label: "做完手上這件", busy: true } : { label: "結束", icon: Square, onClick: endRun };
  } else if (connecting) {
    cards = <ConnectCards connect={connect} devices={devices} />;
    main = connectMain(connect);
    if (connect.step === "home") warn = danger;
    if (connect.noAnswer) warn = <p className="warn"><AlertTriangle size={18} />沒有回應，再按一次</p>;
  } else if (isShow) {
    const unlocked = progress.stages.dynamic.status === "passed", watch = { icon: MonitorPlay, onClick: openShow };
    cards = <LaunchCards running={running} unlocked={unlocked} view={live.view} turning={turning} people={people} nudge={nudge} onTurning={() => setTurning(!turning)} onPeople={() => setPeople(!people)} />;
    if (running) main = running.ending ? { label: "做完手上這件", busy: true } : { label: "結束", icon: Square, onClick: endRun };
    else if (starting) { main = { label: "啟動中", busy: true }; }
    else if (unlocked) main = { label: RUN_WAYS[way].start, icon: Play, onClick: startShow, wait: !people || !turning };
    else main = { label: "看示範", ...watch };
    extra = starting ? stopStart : running || unlocked ? <SideButton label="打開展示網" {...watch} /> : <SideButton icon={ArrowLeft} label="回工作台" onClick={() => go(firstOpen(progress))} />;
    if (running || unlocked) warn = <>{runTrouble}{danger}</>;
  } else if (isConnect) {
    main = connected ? { label: "下一關", icon: ArrowRight, onClick: () => go(progress.stages[next].trusted ? firstOpen(progress) || SHOW_ID : next) } : connectMain(connect);
    cards = <ConnectCards connect={connect} devices={devices} />;
    if (connected) extra = <SideButton icon={RotateCcw} label="重做" onClick={redo} />;
    else if (connect.noAnswer) warn = <p className="warn"><AlertTriangle size={18} />沒有回應，再按一次</p>;
    else if (connect.step === "home") warn = danger;
  } else if (isDynamic && running && !flow) { // 重新整理或展示用的運轉：只給結束
    main = running.ending ? { label: "做完手上這件", busy: true } : { label: "結束", icon: Square, onClick: endRun };
    cards = <LaunchCards running={running} view={live.view} />;
    warn = <>{runTrouble}{danger}</>;
  } else if (isDynamic && lacking) {
    cards = <MissingCards progress={progress} onGo={go} />;
    warn = <p className="warn"><AlertTriangle size={18} />這幾關過了才能啟動</p>;
    main = { label: "知道了", icon: Check, onClick: () => setLacking(false) };
  } else if (isDynamic && flow?.step && !complete) {
    const plan = dynamicPlan(flow);
    main = starting ? { label: "啟動中", busy: true } : plan.main;
    cards = <DynamicCards d={flow} progress={progress} />;
    if (starting) extra = stopStart; else if (plan.extra?.length) extra = plan.extra.map((one) => <SideButton key={one.label} {...one} />);
    warn = <>{plan.why && <p className="why float" role="alert"><AlertTriangle size={18} />{plan.why}</p>}{plan.danger && danger}</>;
  } else if (flow && !complete && ((current === "arm" && flow.part) || (current === "static" && flow.lane))) {
    const plan = current === "arm" ? armPlan(flow) : staticPlan(flow);
    main = plan.main;
    cards = current === "arm" ? <ArmCards a={flow} /> : <StaticCards s={flow} />;
    if (plan.extra?.length) extra = plan.extra.map((one) => <SideButton key={one.label} {...one} />);
    if (plan.why) warn = <p className="why float" role="alert"><AlertTriangle size={18} />{plan.why}</p>;
    else if (plan.danger) warn = danger;
  } else if (flow?.step && !complete && ["camera", "vision", "timing"].includes(current)) {
    // 主卡在右邊，按鈕也在卡片裡
  } else if (passed) {
    main = next ? { label: "下一關", icon: ArrowRight, onClick: () => go(next) } : { label: "到展示網", icon: MonitorPlay, onClick: () => go(SHOW_ID) };
    extra = <><SideButton icon={RotateCcw} label="重做" onClick={redo} /><SideButton icon={Play} label="看示範" onClick={replay} /></>;
  } else if (skipped && !working) {
    main = { label: "下一關", icon: ArrowRight, onClick: () => go(next) };
    extra = <><SideButton icon={RotateCcw} label="要做" onClick={unskip} /><SideButton icon={Play} label="看示範" onClick={replay} /></>;
  } else if (canReuse(progress, current) && !working) {
    main = checking ? { label: "核對中", busy: true } : { label: "沿用上次", icon: CircleCheck, onClick: reuse };
    if (!checking) extra = <><SideButton icon={RotateCcw} label="重做" onClick={redo} /><SideButton icon={Play} label="看示範" onClick={replay} /></>;
  } else if (!working) {
    main = { label: BEGIN[current] || "開始", icon: Play, onClick: begin };
    if (canLoad || demo.ended) extra = <>{canLoad && <SideButton icon={FolderInput} label="載入測過的" onClick={() => setGroups("load")} />}{demo.ended && <SideButton icon={RotateCcw} label="看示範" onClick={replay} />}</>;
  } else if (complete) {
    main = { label: "核對中", busy: true };
    cards = isCheck ? <CheckCards check={check} /> : <StepCards progress={progress} id={current} />;
  } else if (isCheck) {
    const [first, second] = checkMain(check);
    main = first;
    if (second) extra = <SideButton {...second} />;
    cards = <CheckCards check={check} />;
    if (["X", "Y", "Z", "home"].includes(check.part) && check.phase === "idle" && !check.note) warn = danger;
  } else { // 做到一半、但所有步驟都是試做的：前面都過了之後要重來
    main = { label: "再試一次", icon: RotateCcw, onClick: redo };
    cards = <StepCards progress={progress} id={current} />;
  }
  if (isOptional(current) && !passed && !skipped && !complete && !checking && !tool && !connecting && main && !main.busy) extra = <>{extra}<SideButton icon={SkipForward} label="略過" onClick={skip} /></>;
  if (problem && !tool && !connecting) warn = <p className="warn" role="alert"><AlertTriangle size={18} />{reason(problem, "")}</p>;

  const stageCard = !flowing || complete || !flow.step ? null
    : current === "camera" ? <CameraStage c={flow} progress={progress} box={card} onBig={showBig} onLoupe={showLoupe} />
      : current === "vision" ? <VisionStage v={flow} progress={progress} box={card} onBig={showBig} />
        : current === "timing" ? <TimingStage m={flow} progress={progress} box={card} /> : null;
  const trial = working && !canOperate(progress, current);
  const beat = isConnect ? connect.beat : passed ? "done" : !working && !quick ? "watch" : complete || flow?.measuring || (isCheck && ["look", "pick", "held", "empty"].includes(check.phase)) ? "measure" : "do";
  const Icon = isShow ? MonitorPlay : STAGE_ICONS[current];
  const lostArm = ARM_IDS.find((id) => devices.arms[id].link === "lost" || devices.arms[id].home === "fail");
  const againTitle = lostArm ? `${DEVICE_NAMES[`arm.${lostArm}`]}${devices.arms[lostArm].link === "lost" ? "斷線了" : "停在半路"}` : "重新連線";
  const link = connectionReady(devices) && connected ? "ok" : connected || progress.stages.connect.status === "recheck" ? "bad" : "none";
  const measuring = !isShow && stageIndex(current) >= stageIndex("camera"); // 第 3 關起，誤差一直看得到
  const labelWords = useMemo(() => DIR_WORDS.world, []);

  const onProgress = (kind) => {
    const now = Date.now();
    setProblem(null); setLacking(false);
    if (kind === "restart") { source.test.restart(); return; } // 停在原本那一關
    setAgain(null); setTool(null);
    if (kind === "reset") { source.test.restart({ fresh: true }); dispatch({ type: "reset" }); setStarted({}); replay(); }
    if (kind === "pass" || kind === "all") {
      if (kind === "all" || isConnect) source.test.connected();
      const { session } = source.getState();
      for (const id of kind === "all" ? STAGE_IDS : [current]) dispatch({ type: "pass", id, result: "假資料", at: now, session, data: { manual: { directions: source.test.directions }, timing: source.test.timing, dynamic: source.test.dynamic }[id] });
    }
  };

  return (
    <div className={`app ${measuring ? "with-errors" : ""}`}>
      <header className="top">
        <div className="top-left"><h1>工作台</h1>
          <Groups progress={progress} locked={busy || Boolean(running)} open={groups} onOpen={setGroups} onLoad={load} onUse={(id) => { dispatch({ type: "use-group", id }); setChecking(null); setStarted({}); replay(); }} onNew={() => { dispatch({ type: "new-group" }); setChecking(null); setStarted({}); replay(); }} onRestore={source.restoreConfig && restore} /></div>
        <Path progress={progress} onGo={go} />
        {!source.test && <em className="real-chip">真設備</em>}
        {source.test && <FakePanel test={source.test} fake={source.fake} running={Boolean(running)} stage={current} onProgress={onProgress} stagePassable={!isShow && !passed && !running && canOperate(progress, current)}
          armsUp={Object.fromEntries(ARM_IDS.map((id) => [id, devices.arms[id].home === "yes"]))} calm={calm.calm} systemCalm={calm.system} onCalm={calm.set} />}
      </header>
      {measuring && <Errors progress={progress} />}

      <main className={`work ${tool ? "tool-open" : ""} ${stageCard ? "stage-open" : ""}`} ref={area}>
        <Scene ref={scene} model={model} calm={calm.calm} onDemoEnd={onDemoEnd} onPickArm={onPickArm} onPickDir={onPickDir}
          label={`輸送帶、三台鏡頭、左臂與右臂的 3D 模型${demoId ? "，正在播放示範" : ""}`} />

        {showDots && <div className="dots" aria-hidden="true">{DEVICE_KEYS.map((key) => (
          <Dot key={key} device={key} refs={dots} mode={devices.arms[key.slice(4)]?.home === "busy" ? "busy" : modes[key]} checked={connect.working === "verify"} />
        ))}</div>}
        {gizmo && <div className="dots" aria-hidden="true">{gizmo.dirs.map(({ key }) => (
          <span key={key} className={`dir ${key === gizmo.pick ? gizmo.tone : ""}`} ref={(node) => { labels.current[key] = node; }}>{tool === "manual" ? key : labelWords[key]}</span>
        ))}</div>}

        {tagged.length > 0 && <div className="dots" aria-hidden="true">{tagged.map((one) => <span key={one.key} className={`cross-tag ${one.state}`} ref={(node) => { tags.current[one.key] = node; }}>{one.id}</span>)}</div>}
        {stageCard}

        <div className="tag">
          <span className="tag-icon"><Icon size={24} /></span>
          <strong>{isShow ? "展示網" : stage.name}</strong>
          {!isShow && <ol className="beats" aria-label="四拍">{BEATS.map(([id, word]) => <li key={id} aria-current={beat === id ? "step" : undefined} className={BEATS.findIndex(([b]) => b === beat) > BEATS.findIndex(([b]) => b === id) ? "past" : ""}>{word}</li>)}</ol>}
          {demoId && <em className="chip demo">示範</em>}
          {flow && ["camera", "arm"].includes(current) && <em className="chip origin">{ORIGIN_WORD}</em>}
        </div>

        <div className="results">
          {running && !(isShow || isDynamic) && <button type="button" className="result run" onClick={() => go(running.mode === "show" ? SHOW_ID : "dynamic")}><LoaderCircle className="spin" size={18} />動態運轉中</button>}
          {!isShow && passed && !running && <div className={`result ${row.trusted ? "recheck" : "ok"}`} aria-live="polite"><Check size={20} strokeWidth={3} />{isConnect ? "已連線" : row.trusted ? "沒核對過" : "通過"}</div>}
          {skipped && <div className="result skipped"><SkipForward size={18} />已略過</div>}
          {!isShow && row.status === "recheck" && <div className="result recheck"><AlertTriangle size={19} />要重驗</div>}
          {devices.unsaved && <div className="result recheck" role="alert"><AlertTriangle size={19} />{devices.unsaved === "disk" ? "硬碟滿了，沒存到" : "還沒存到"}</div>}
          {trial && row.status !== "recheck" && <div className="result trial"><Info size={18} />試做，不算通過</div>}
        </div>
        {toast && <div className="toast" role="status">{toast.startsWith("先") ? <AlertTriangle size={18} /> : <Check size={18} strokeWidth={3} />}{toast}</div>}

        <div className="side" ref={side}><Pips states={pipStates} screens={screens} turns={devices.turns} awake={Object.fromEntries(CAMERA_IDS.map((id) => [id, devices.cameras[id].live]))} live={real || !demoId || Boolean(running)} onOpen={(id) => { if (!running || id === "main") setCamera(id); setTool("camera"); }} /></div>

        <ToolBar tool={tool} link={link} onTool={(id) => { if (running) setCamera("main"); setTool(id); }} />
        {tool === "manual" && <ManualTool m={manual} box={card} onClose={() => setTool(null)} onDynamic={() => go("dynamic")} />}
        {tool === "connect" && <ConnectTool box={card} devices={devices} onClose={() => setTool(null)} onConnect={() => reconnect()} onRescan={rescan} />}
        {tool === "camera" && <CameraTool box={card} source={source} devices={devices} id={running ? "main" : camera} onPick={setCamera} onClose={() => setTool(null)} onConnect={() => reconnect("camera")} onRescan={rescan} onScreen={onScreen} />}

        {tool === "adjust" && <AdjustTool box={card} source={source} running={Boolean(running) || starting} busy={busy} way={nowWay} onWay={setWay} canSwitch={canSwitch} switching={Boolean(nowRun?.switching)} onSwitch={switchRun} belt={tuneBelt} lead={settingsOf(progress).lead} side={sidesOf(progress)} extra={extraNow(progress)} pair={nowPair} onPair={setPair} leadLocked={starting || (Boolean(running) && activeGroup(progress).verified)}
          model={progress.stages.vision.data?.model || null} onLead={changeLead} onModel={changeModel} onMore={canTune ? () => setTuning(true) : null} onClose={() => setTool(null)} />}

        <div className={`dock ${tool === "manual" ? "beside" : ""}`} ref={dock}>
          {connecting && (
            <div className={`again ${lostArm ? "bad" : ""}`} role="alert"><strong>{lostArm ? <AlertTriangle size={18} /> : <RotateCcw size={18} />}{againTitle}</strong>
              {!connect.busy && <button type="button" className="icon-button" aria-label="先關掉" onClick={() => { connect.cancel(); setAgain(null); }}><X size={18} /></button>}</div>
          )}
          {cards}
          {warn}
          {main && <div className="dock-row"><MainButton {...main} />{(extra || canWire) && <div className="dock-extra">{extra}{canWire && <SideButton icon={Cable} label="認設備" onClick={() => setWiring(true)} />}</div>}</div>}
        </div>
      </main>
      <button type="button" className="theme-flip" aria-label={dark ? "換成淺色" : "換成深色"} title={dark ? "淺色" : "深色"} onClick={flipTheme}>{dark ? <Sun size={17} /> : <Moon size={17} />}</button>
      <WriteCard asking={source.asking} />
      {wiring && <DeviceCard source={source} onClose={() => setWiring(false)} onDone={(changed, part) => { setWiring(false); if (changed.cameras || changed.ports) dispatch({ type: "wired", ...changed }); setToast([changed.cameras || changed.ports ? "記好了，再連一次" : "沒有變", part].filter(Boolean).join("。")); }} />}
      {tuning && <TuneCard source={source} belt={tuneBelt} onFork={fork} onClose={() => setTuning(false)} onDone={(belt) => { setTuning(false); dispatch({ type: "tuned", belt }); setToast(forked.current ? "設定好了，開了新的一組" : "設定好了，第一件先看著吸"); forked.current = null; }} />}
      {devices.replaced && (
        <div className="write-back" role="alertdialog" aria-modal="true" aria-label="已在別的頁面打開">
          <section className="write-card moved"><header><AlertTriangle size={24} /><strong>工作台在別的頁面打開了</strong></header>
            <p>這一頁不能再操作。{running ? "運轉還在，要停按「結束」。" : "要用這一頁，按重新整理。"}</p>
            <footer>{running && <MainButton label="結束運轉" icon={Square} onClick={endRun} />}<MainButton label="重新整理" icon={RefreshCw} onClick={() => location.reload()} /></footer></section>
        </div>
      )}
    </div>
  );
}
