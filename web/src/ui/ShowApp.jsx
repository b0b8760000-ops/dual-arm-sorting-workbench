// 展示網：另一個視窗開的全頁，只看不操作。資料只有一個來源：後端那一包（data/contract.js 的 Snapshot）。
// 第 8 關沒過就播示範；資料中斷就整個停住，不自己編。
import { look } from "../data/look.js";
import { LiveImage } from "./LiveImage.jsx";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Box, Camera, ChartNoAxesColumn, Check, CircleHelp, FlaskConical, Maximize, Minimize, MonitorPlay, OctagonAlert, ScanLine, Unplug, X } from "lucide-react";
import { createDemoShow } from "../data/demo-show.js";
import { ARM_IDS, CAMERA_IDS } from "../data/contract.js";
import { useFeed } from "../flow/use-feed.js";
import { BINS, laneById } from "../scene/layout.js";
import { waiting } from "../scene/motion.js";
import { solveDown } from "../scene/robot.js";
import { LANE_IDS } from "../flow/targets.js";
import { ArmIcon, ProductIcon } from "./icons.jsx";
import { Scene } from "./Scene.jsx";
import { useCalm } from "./use-calm.js";
import { ARM_NAMES, LANE_NAMES, MISSED, PRODUCT_NAMES, VERDICTS } from "./words.js";

const REST = Object.fromEntries(ARM_IDS.map((id) => [id, { to: solveDown(waiting(id)).map((value) => (value * 180) / Math.PI), ms: 600, suction: "off" }]));
const ALL_ON = Object.fromEntries([...CAMERA_IDS.map((id) => `camera.${id}`), ...ARM_IDS.map((id) => `arm.${id}`)].map((key) => [key, "on"]));
const LIGHTS = [[Camera, "拍到"], [ScanLine, "判定"], [ArmIcon, "吸走"], [Box, "入盒"]];
const clock = (seconds) => [seconds >= 3600 && Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60].filter((part) => part !== false).map((part) => String(part).padStart(2, "0")).join(":");
const ISSUES = { "arm-stopped": "停住了", "arm-lost": "斷線", "vision-stopped": "辨識停了", "vision-silent": "鏡頭沒消息", "switch-failed": "模式沒換成", closed: "程式關掉了" };

/** 數字變了就跳一下。 */
function Num({ value, children }) { return <b key={value} className="bump">{children ?? value}</b>; }

function Stat({ tone = "", icon: Icon, name, value, unit }) {
  return <div className={`stat ${tone}`}><span>{Icon && <Icon size={22} strokeWidth={3} />}{name}</span><strong><Num value={value} />{unit && value !== "－" && <small>{unit}</small>}</strong></div>;
}

function ArmCard({ id, row, on, refs }) {
  const tone = row.broken ? "bad" : row.active && on ? "live" : "";
  return (
    <div className="pin" ref={(node) => { refs.current[`arm.${id}`] = node; }}>
      <section className={`arm-card arm-${id} ${tone}`}>
        <header><ArmIcon size={24} /><strong>{ARM_NAMES[id]}</strong>{row.item && <em>#{row.item}</em>}</header>
        <p>{row.broken ? <AlertTriangle size={18} /> : null}{row.state}</p>
        <footer><span title="手臂做完整套動作的次數"><Check size={17} strokeWidth={4} />完成 <Num value={row.done} /></span><span className={row.missed ? "warned" : ""}><X size={17} strokeWidth={4} />未攔截 <Num value={row.missed} /></span></footer>
      </section>
    </div>
  );
}

function Shot({ item }) {
  return item.image ? <img className="shot" src={item.image} alt="瑕疵截圖" /> : <div className="shot"><span><ProductIcon product={item.product} bad size={92} /></span><em>示意圖</em></div>;
}

function DataPanel({ view, snap, onClose }) {
  const { values } = snap, last = (id, key) => { const one = view.items.filter((item) => item.arm === id && item[key] !== null && (key !== "down" || item.steps.length > 3)).at(-1); return one ? one[key].toFixed(key === "down" ? 2 : 1) : "－"; };
  const rows = [["提前量", (id) => values.lead[id].toFixed(2), "秒"], ["下降", (id) => last(id, "down"), "秒"], ["一圈", (id) => last(id, "cycle"), "秒"], ["移動速度", (id) => values.arm[id].travel, ""], ["下降速度", (id) => values.arm[id].down, ""]];
  return (
    <aside className="show-panel data" aria-label="數據">
      <header><ChartNoAxesColumn size={24} /><strong>數據</strong><button type="button" className="icon-button" aria-label="收起數據" onClick={onClose}><X size={22} /></button></header>
      <p className="belt-row"><span>帶速（設定）</span><b>{values.belt.toFixed(1)}</b><small>mm/秒</small></p>
      <table><thead><tr><td /><th scope="col" className="arm-left">左臂</th><th scope="col" className="arm-right">右臂</th><td /></tr></thead>
        <tbody>{rows.map(([name, pick, unit]) => <tr key={name}><th scope="row">{name}</th><td>{pick("left")}</td><td>{pick("right")}</td><td>{unit}</td></tr>)}</tbody></table>
      <h2>最近的物品</h2>
      <ol>{view.items.filter((item) => item.verdict).slice(-7).reverse().map((item) => (
        <li key={item.id} className={item.result === "missed" ? "missed" : item.verdict}><em>#{item.id}</em><ProductIcon product={item.product} bad={item.verdict === "defect"} size={36} /><span>{LANE_NAMES[item.lane]}</span>
          <strong>{item.verdict === "good" ? "放行" : item.verdict === "unknown" ? "未判定" : item.result === "done" ? "吸走了" : item.result === "missed" ? MISSED[item.reason] || MISSED.unknown : "處理中"}</strong></li>
      ))}</ol>
    </aside>
  );
}

function FakeMenu({ source, demo, isDemo, calm }) {
  const [open, setOpen] = useState(false), [cut, setCut] = useState(source.test.isBroken), [note, setNote] = useState("");
  const inject = (key) => { setNote((isDemo ? demo : source).test.inject(key) ? "下一件會發生" : "現在沒有可以用的那一件"); };
  const toggle = () => { source.test.setBroken(!cut); demo.test.setBroken(!cut); setCut(!cut); };
  return (
    <div className="fake">
      <button type="button" className="fake-chip" aria-expanded={open} onClick={() => { setOpen(!open); setNote(""); }}><FlaskConical size={18} />{source.fake ? "假資料" : "模擬"}{cut && <b>1</b>}</button>
      {open && (
        <div className="fake-panel">
          <button type="button" className="switch" role="switch" aria-checked={cut} onClick={toggle}><span>資料中斷</span><i /></button>
          <h2>下一件會</h2>
          <div className="fake-grid">{[["line.late", "來不及"], ["line.blur", "沒看清楚"], ["line.slip", "沒吸到"], ["line.arm.left", "左臂停住"], ["line.arm.right", "右臂停住"]].map(([key, name]) => <button type="button" key={key} onClick={() => inject(key)}>{name}</button>)}</div>
          {note && <p className="tip" role="status">{note}</p>}
          <button type="button" className="switch" role="switch" aria-checked={calm.calm} disabled={calm.system} onClick={() => calm.set(!calm.calm)}><span>少動畫{calm.system ? "（系統已開）" : ""}</span><i /></button>
        </div>
      )}
    </div>
  );
}

export function ShowApp({ source }) {
  const calm = useCalm();
  const [demo] = useState(createDemoShow);
  const real = useFeed(source.readShow, true);
  const isDemo = real.snap ? !real.snap.unlocked : false;
  const played = useFeed(demo.readShow, isDemo);
  const now = isDemo ? played : real, { feed, view, snap, broken } = now;
  const [panel, setPanel] = useState({ data: false, camera: false });
  const [full, setFull] = useState(false), [quiet, setQuiet] = useState(false);
  const flip = (key) => setPanel((old) => ({ ...old, [key]: !old[key] }));

  useEffect(() => { document.title = "展示網"; }, []);
  useEffect(() => { if (isDemo) demo.restart(); }, [isDemo]);
  useEffect(() => {
    let timer = 0;
    const change = () => setFull(Boolean(document.fullscreenElement));
    const wake = () => { setQuiet(false); clearTimeout(timer); timer = setTimeout(() => setQuiet(true), 4000); }; // 全螢幕時沒人動滑鼠就收起按鈕
    document.addEventListener("fullscreenchange", change); document.addEventListener("pointermove", wake); document.addEventListener("keydown", wake);
    return () => { clearTimeout(timer); document.removeEventListener("fullscreenchange", change); document.removeEventListener("pointermove", wake); document.removeEventListener("keydown", wake); };
  }, []);
  const toggleFull = () => { (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch(() => {}); };

  const run = snap?.run || null, over = Boolean(view?.over), going = Boolean(run) && !over;
  const state = broken ? ["cut", Unplug, "資料中斷"] : !snap ? ["wait", CircleHelp, "讀取中"] : isDemo ? ["demo", MonitorPlay, "示範"] : !run ? ["idle", MonitorPlay, "還沒運轉"] : over ? (view.issues.length ? ["cut", OctagonAlert, "異常結束"] : ["idle", Check, "已結束"]) : run.ending ? ["ending", ArmIcon, "做完手上這件"] : ["run", ArmIcon, "運轉中"];
  const [tone, StateIcon, word] = state;

  // ---- 3D：讓開四邊的字 ----
  const scene = useRef(null), pins = useRef({}), hole = useRef(null);
  const model = useMemo(() => ({ view: "overview", look: { box: [40, 1480, -250, 600, 0, 250], yaw: -10, pitch: 40 }, work: null, lanes: null, devices: ALL_ON, grown: { lanes: true, bins: true }, colored: true, arms: REST, beams: going ? ["camera.main"] : [], demoId: null, demoKey: null, gizmo: null, ghost: null, pickArms: false, line: { hold: null } }), [going]);
  useLayoutEffect(() => { scene.current?.setFeed(feed); }, [feed]);
  useLayoutEffect(() => { scene.current?.setPins({ ...pins.current }); });
  useLayoutEffect(() => { scene.current?.setBig(panel.camera && hole.current ? { id: "main", element: hole.current } : null); }, [panel.camera]);
  const area = useRef(null);
  useLayoutEffect(() => {
    const measure = () => {
      const { width, height } = area.current.getBoundingClientRect(), k = height / 1080;
      scene.current?.setSafe({ left: panel.camera ? width * 0.27 : width * 0.03, right: panel.data ? width * 0.31 : width * 0.09, top: 175 * k, bottom: 235 * k });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(area.current);
    return () => observer.disconnect();
  }, [panel.data, panel.camera]);

  const lit = view?.lights || { on: -1, free: false, stopped: false };
  const pops = view ? [...view.skips.map((item) => ({ item, kind: "skip" })), ...view.proofs.filter((item) => !view.skips.some((one) => one.id === item.id)).map((item) => ({ item, kind: "proof" }))].slice(0, 2) : [];
  const pin = useCallback((key) => (node) => { pins.current[key] = node; }, []);
  return (
    <div className={`showpage ${broken ? "cut" : ""} ${panel.data && panel.camera ? "tight" : ""} ${full && quiet ? "quiet" : ""}`} ref={area}>
      <Scene ref={scene} model={model} calm={calm.calm} label="輸送帶與兩支手臂的 3D 畫面，照後端資料播放" />

      {view && <div className="pins">
        <div className="pin" ref={pin("lanes")}><div className="lane-stack">{[...LANE_IDS].reverse().map((lane) => { const item = view.lanes[lane]; return <span key={lane} className={`lane-chip ${item?.verdict || ""}`}><small style={{ background: laneById[lane].color }}>{lane.slice(1)}</small>{item ? <em key={item.id} className="bump">{item.verdict === "good" ? <Check size={20} strokeWidth={4} /> : item.verdict === "defect" ? <X size={20} strokeWidth={4} /> : <CircleHelp size={20} />}{VERDICTS[item.verdict]}</em> : <em>－</em>}</span>; })}</div></div>
        {BINS.map(({ arm, product }) => { const key = `${arm}.${product}`, count = view.boxes[key] || 0; return <div className="pin" key={key} ref={pin(`bin.${key}`)}><span className={`bin-chip ${arm}`} title="手臂做完放盒動作的次數，不代表真的進盒"><ProductIcon product={product} size={34} /><small>放盒動作</small><Num value={count} /></span></div>; })}
        {ARM_IDS.map((id) => <ArmCard key={id} id={id} row={view.arms[id]} on={going && !broken} refs={pins} />)}
      </div>}

      <header className="show-top">
        <div className={`state ${tone}`} role="status"><StateIcon size={26} /><strong>{word}</strong></div>
        <ol className="lights" aria-label="這一件走到哪">{LIGHTS.map(([Icon, name], index) => {
          const pass = lit.free && index >= 2, on = !pass && index <= lit.on, stop = lit.stopped && index === lit.on + 1;
          return <li key={name} className={stop ? "stop" : on ? (index === lit.on ? "on" : "past") : pass ? "free" : ""}><i>{stop ? <X size={30} strokeWidth={3} /> : <Icon size={30} />}</i><span>{stop ? "沒攔到" : pass && index === 2 ? "放行" : pass ? "－" : name}</span></li>;
        })}</ol>
        <div className="show-right">
          {source.test && <FakeMenu source={source} demo={demo} isDemo={isDemo} calm={calm} />}
          <time aria-label="經過時間">{clock(view?.seconds || 0)}</time>
          <button type="button" className="show-button" aria-pressed={panel.data} disabled={!view} onClick={() => flip("data")}><ChartNoAxesColumn size={22} />數據</button>
          <button type="button" className="show-button" aria-pressed={panel.camera} onClick={() => flip("camera")}><Camera size={22} />鏡頭</button>
          <button type="button" className="show-button" aria-label={full ? "離開全螢幕" : "全螢幕"} onClick={toggleFull}>{full ? <Minimize size={22} /> : <Maximize size={22} />}</button>
        </div>
      </header>

      {panel.camera && <aside className="show-panel camera" aria-label="主鏡頭"><div className="hole" ref={hole}><em>{isDemo ? "示範畫面" : ["主鏡頭", look.picture, over ? "沒在辨識" : ""].filter(Boolean).join("・")}</em>{!isDemo && run && <LiveImage camera="main" every={over ? 150 : 30} lines />}</div></aside>}
      {panel.data && view && <DataPanel view={view} snap={snap} onClose={() => flip("data")} />}

      <div className={`pops ${panel.camera ? "low" : ""}`} aria-live="polite">
        {view?.issues.map((one) => <section key={one.id} className="pop issue"><OctagonAlert size={34} /><div><strong>{one.arm ? ARM_NAMES[one.arm] : "程式"}{ISSUES[one.code] || "異常"}</strong><small>到工作台處理</small></div></section>)}
        {pops.map(({ item, kind }) => (
          <section key={`${kind}.${item.id}`} className={`pop ${kind}`}>
            <Shot item={item} />
            <div><small>#{item.id}　{LANE_NAMES[item.lane]}</small><strong>{kind === "skip" ? "未攔截" : `${PRODUCT_NAMES[item.product]}瑕疵`}</strong><span>{kind === "skip" ? MISSED[item.reason] || MISSED.unknown : <><ArmIcon size={18} />{ARM_NAMES[item.arm]}{view.arms[item.arm].broken ? "停住，沒處理" : "處理"}</>}</span></div>
          </section>
        ))}
      </div>

      {broken && <div className="cut-note" role="alert"><Unplug size={64} /><strong>資料中斷</strong><small>{broken.at ? `停在 ${new Date(broken.at).toLocaleTimeString("zh-TW", { hour12: false })}` : "後端沒有回應"}</small></div>}
      {!broken && snap && !run && <div className="cut-note calm-note"><MonitorPlay size={56} /><strong>還沒運轉</strong><small>到工作台按「開始運轉」</small></div>}

      <footer className="stats">
        <Stat name="檢測" value={view?.total ?? 0} /><Stat tone="good" icon={Check} name="良品" value={view?.counts.ok ?? 0} /><Stat tone="bad" icon={X} name="瑕疵" value={view?.counts.ng ?? 0} />
        <Stat tone="unknown" icon={CircleHelp} name="未判定" value={view?.counts.unknown ?? 0} /><Stat name="良率" value={view?.yield == null ? "－" : view.yield.toFixed(1)} unit="%" />
      </footer>
    </div>
  );
}
