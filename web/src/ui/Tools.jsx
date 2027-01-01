import { look } from "../data/look.js";
import { LiveImage } from "./LiveImage.jsx";
import { useEffect, useRef, useState } from "react";
import { AlertTriangle, AppWindow, Camera, Check, Gamepad2, LoaderCircle, Lock, Plug, RotateCcw, RotateCw, ScanLine, SlidersHorizontal, Video, VideoOff, X } from "lucide-react";
import { CAMERA_IDS, connectionReady, isBusy } from "../data/contract.js";
import { MainButton } from "./Card.jsx";
import { armState, CAMERA_STATE } from "./ConnectCards.jsx";
import { ArmIcon } from "./icons.jsx";
import { frameOf } from "../scene/lens.js";
import { DEVICE_NAMES, LANE_NAMES } from "./words.js";

const TOOLS = [["connect", "連線", Plug], ["manual", "手動", Gamepad2], ["camera", "鏡頭", Camera], ["adjust", "調整", SlidersHorizontal]];

/** 右側工具列：任何一關都能打開。再按一次就收起。 */
export function ToolBar({ tool, onTool, link }) {
  return (
    <nav className="tools" aria-label="工具">
      {TOOLS.map(([id, name, Icon]) => (
        <button type="button" key={id} id={`tool-${id}`} aria-expanded={tool === id} onClick={() => onTool(tool === id ? null : id)}>
          <Icon size={22} /><span>{name}</span>
          {id === "connect" && link !== "none" && <b className={`tool-badge ${link}`}>{link === "ok" ? <Check size={10} strokeWidth={4} /> : "!"}<span className="sr">{link === "ok" ? "已連線" : "沒連好"}</span></b>}
        </button>
      ))}
    </nav>
  );
}

/** 工具卡的外框：Esc 或 × 收起，焦點回到工具列。 */
export function ToolCard({ id, icon: Icon, name, extra, onClose, children, box, className = "" }) {
  const own = useRef(null);
  const ref = box || own;
  useEffect(() => {
    const before = document.getElementById(`tool-${id}`);
    ref.current?.focus({ preventScroll: true });
    return () => before?.focus({ preventScroll: true });
  }, [id, ref]);
  return (
    <section className={`tool-card ${id} ${className}`} ref={ref} tabIndex={-1} aria-label={name} onKeyDown={(event) => { if (event.key === "Escape") onClose(); }}>
      <header><Icon size={22} /><strong>{name}</strong>{extra}<button type="button" className="icon-button" aria-label="收起" onClick={onClose}><X size={20} /></button></header>
      {children}
    </section>
  );
}

/** 重新掃描會讓兩臂斷線，按之前先說。 */
function Rescan({ onRescan, disabled }) {
  const [ask, setAsk] = useState(false);
  if (!ask) return <button type="button" className="soft wide" disabled={disabled} onClick={() => setAsk(true)}><ScanLine size={19} />重新掃描</button>;
  return (
    <div className="ask" role="alert">
      <p><AlertTriangle size={19} />兩臂會<b>斷線</b>，要重新回原點</p>
      <div className="pair"><button type="button" className="soft" onClick={() => setAsk(false)}>不要</button><button type="button" className="soft dark" onClick={onRescan}><ScanLine size={19} />重新掃描</button></div>
    </div>
  );
}

export function ConnectTool({ devices, onClose, onConnect, onRescan, box }) {
  const ready = connectionReady(devices), busy = isBusy(devices), running = Boolean(devices.dynamic);
  const rows = [...CAMERA_IDS.map((id) => [`camera.${id}`, Camera, CAMERA_STATE[devices.cameras[id].state]]), ...["left", "right"].map((id) => [`arm.${id}`, ArmIcon, armState(devices.arms[id])])];
  return (
    <ToolCard id="connect" icon={Plug} name="連線" onClose={onClose} box={box}>
      <div className="tool-body">
        <ul className="links">
          {rows.map(([key, Icon, [state, tone]]) => (
            <li key={key} className={tone}><span>{tone === "busy" ? <LoaderCircle className="spin" size={20} /> : <Icon size={20} />}</span><strong>{DEVICE_NAMES[key]}</strong><em>{state === "在原點" ? "已連線" : state}</em></li>
          ))}
        </ul>
        {running ? <p className="locked"><Lock size={18} />動態運轉中</p>
          : ready || busy ? <Rescan onRescan={onRescan} disabled={busy} />
            : <MainButton label="重新連線" icon={RotateCcw} onClick={onConnect} />}
      </div>
    </ToolCard>
  );
}

/** 鏡頭裝的方向不同時，把畫面轉正。量過的換算會跟著換，不用重做。 */
function Turn({ source, id, turn, disabled }) {
  const [saving, setSaving] = useState(false);
  const press = () => { setSaving(true); source.turnCamera({ camera: id, turn: (turn + 90) % 360 }).catch(console.error).finally(() => setSaving(false)); };
  return <p className="turn-row"><span>輸送帶在畫面裡往上走，才是正的</span><button type="button" className="soft" disabled={disabled || saving} onClick={press}><RotateCw size={18} />轉 90°</button></p>;
}

const VIEW_STATE = { idle: [Video, "未開"], busy: [LoaderCircle, "掃描中"], fail: [VideoOff, "沒有畫面"] };
/** 放大看一台。只是看，不會碰到手臂。 */
export function CameraTool({ source, devices, id, onPick, onClose, onConnect, onRescan, onScreen, box }) {
  const [open, setOpen] = useState(null), [spot, setSpot] = useState(null); // spot：點了畫面上哪一點、那一點的座標
  const running = Boolean(devices.dynamic), state = devices.cameras[id].state;
  useEffect(() => setSpot(null), [id, state, devices.turns?.[id]]);
  const ask = async (event) => {
    const picture = event.currentTarget.querySelector("img");
    if (!picture || !source.pointAt) return;
    const box = picture.getBoundingClientRect(), x = (event.clientX - box.left) / box.width, y = (event.clientY - box.top) / box.height;
    if (x < 0 || x > 1 || y < 0 || y > 1) return;
    setSpot({ x, y, word: "" });
    const got = await source.pointAt({ camera: id, x, y }).catch(() => ({ ok: false }));
    setSpot((old) => (old && old.x === x && old.y === y ? { x, y, word: got.ok ? `X ${got.x}　Y ${got.y}${got.lane ? `　${LANE_NAMES[got.lane]}` : ""}` : "還沒校正" } : old));
  };
  useEffect(() => {
    let alive = true;
    setOpen(null);
    if (state === "ok") source.viewCamera(id).then((result) => { if (alive && result.ok) setOpen(id); }).catch(console.error);
    return () => { alive = false; };
  }, [source, id, state, running]);
  const live = open === id && state === "ok";
  const [Icon, word] = state === "ok" ? [LoaderCircle, "開啟中"] : VIEW_STATE[state];
  const ready = connectionReady(devices), tall = frameOf(id, devices.turns)[0] < 1000;
  return (
    <ToolCard id="camera" icon={Camera} name="鏡頭" onClose={onClose} box={box} extra={(
      <div className="seg" role="group" aria-label="哪一台">
        {CAMERA_IDS.map((one) => <button type="button" key={one} aria-pressed={one === id} disabled={running && one !== "main"} onClick={() => onPick(one)}>{DEVICE_NAMES[`camera.${one}`]}</button>)}
      </div>
    )}>
      <div className={`big-screen ${live ? "live" : state} ${tall ? "tall" : ""}`}>
        <div className="big-hole" ref={(node) => onScreen(live ? node : null)} onClick={live ? ask : undefined}>
          {!live && <span><Icon size={34} className={Icon === LoaderCircle ? "spin" : ""} />{word}</span>}
          {live && <LiveImage camera={id} every={30} />}
          {live && spot && <b className={`spot ${spot.x > 0.6 ? "flip" : ""}`} style={{ left: `${spot.x * 100}%`, top: `${spot.y * 100}%` }}>{spot.word && <small>{spot.word}</small>}</b>}
          {live && (running || look.picture) && <em>{running ? `動態程式的畫面${look.picture && `（${look.picture}）`}` : look.picture}</em>}
        </div>
      </div>
      {live && !running && id !== "main" && source.turnCamera && <Turn source={source} id={id} turn={devices.turns?.[id] ?? 0} disabled={isBusy(devices)} />}
      <footer>
        {running ? <><button type="button" className="soft wide" disabled={!live || !source.cameraWindow} onClick={() => source.cameraWindow().catch(console.error)}><AppWindow size={18} />另開視窗，最順</button><p className="locked"><Lock size={18} />動態運轉中，只看主鏡頭</p></>
          : ready || isBusy(devices) ? <Rescan onRescan={onRescan} disabled={isBusy(devices)} />
            : <MainButton label="重新連線" icon={RotateCcw} onClick={onConnect} />}
      </footer>
    </ToolCard>
  );
}
