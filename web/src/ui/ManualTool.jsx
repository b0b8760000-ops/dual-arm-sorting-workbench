import { AlertTriangle, ArrowDown, ArrowLeft, ArrowRight, ArrowUp, Check, ChevronsDown, ChevronsUp, CircleDot, CircleOff, Eye, Gamepad2, House, Lock, Minus, Move3d, Plus, RefreshCw, RotateCw, Wind } from "lucide-react";
import { JOINT_IDS, LIMITS, SPEED, STEP } from "../arm/rules.js";
import { MainButton } from "./Card.jsx";
import { ArmIcon, CHECK_ICONS } from "./icons.jsx";
import { ToolCard } from "./Tools.jsx";
import { AIR, ARM_NAMES, DIR_WORDS, PEOPLE, reason } from "./words.js";

const TABS = [["move", "移動"], ["suction", "吸盤"], ["joints", "關節"], ["xyz", "座標"]];
/** 四個方向鍵放哪裡：世界＝順著輸送帶看；手臂＝站在手臂後面看。 */
const PLACE = {
  world: { up: "+Y", down: "-Y", left: "-X", right: "+X" },
  arm: { up: "+X", down: "-X", left: "+Y", right: "-Y" },
};
const ARROWS = { up: ArrowUp, down: ArrowDown, left: ArrowLeft, right: ArrowRight };

function Confirm({ check, on, onToggle, nudge }) {
  const Icon = CHECK_ICONS[check.id];
  return (
    <button type="button" key={nudge} className={`confirm ${on ? "ok" : ""} ${!on && nudge ? "nudge" : ""}`} aria-pressed={on} title={check.hint} onClick={onToggle}>
      <Icon size={20} /><strong>{check.name}</strong><small>{on ? "已確認" : "點一下確認"}</small><i>{on && <Check size={14} strokeWidth={4} />}</i>
    </button>
  );
}
function Steps({ value, onChange, unit, label }) {
  const bad = !(Number(value) >= STEP.min && Number(value) <= STEP.max) || String(value).trim() === "";
  return (
    <div className="line"><span>{label}</span>
      <div className="seg">{[1, 5, 10, 20].map((one) => <button type="button" key={one} aria-pressed={Number(value) === one} onClick={() => onChange(one)}>{one}</button>)}</div>
      <label className={`num ${bad ? "bad" : ""}`}><input type="number" inputMode="decimal" min={STEP.min} max={STEP.max} step="0.1" value={value} aria-label={`${label}（${unit}）`} onChange={(event) => onChange(event.target.value)} />{unit}</label>
    </div>
  );
}
function Speed({ value, onChange, unit = "mm/秒" }) {
  return (
    <div className="line"><span>速度</span>
      <input type="range" min={SPEED.min} max={SPEED.max} value={value} aria-label="速度" onChange={(event) => onChange(Number(event.target.value))} />
      <output>{value}<small>{unit}</small></output>
    </div>
  );
}

function MovePane({ m }) {
  const words = DIR_WORDS[m.frame];
  const key = (dir, Icon, area) => (
    <button type="button" key={dir} className={`pad-key ${m.problem && m.dir === dir ? "bad" : ""}`} style={area ? { gridArea: area } : undefined} aria-pressed={m.dir === dir}
      aria-label={`${dir} ${words[dir]}`} onClick={() => m.setDir(dir)} onPointerEnter={() => m.peek(dir)} onPointerLeave={() => m.peek(null)}><Icon size={19} /><b>{dir}</b></button>
  );
  return (
    <>
      <div className="seg full" role="group" aria-label="方向怎麼看">
        <button type="button" aria-pressed={m.frame === "arm"} onClick={() => m.setFrame("arm")}><ArmIcon size={18} />手臂方向</button>
        <button type="button" aria-pressed={m.frame === "world"} className={m.hasWorld ? "" : "shut"} onClick={() => m.setFrame("world")}>{m.hasWorld ? <Move3d size={18} /> : <Lock size={16} />}世界方向</button>
      </div>
      <div className={`pads arm-${m.arm}`}>
        <div className="pad cross">
          {Object.entries(PLACE[m.frame]).map(([area, dir]) => key(dir, ARROWS[area], area))}
          <span className="pad-core" style={{ gridArea: "core" }}><ArmIcon size={24} /></span>
        </div>
        <div className="pad lift">{key("+Z", ChevronsUp)}{key("-Z", ChevronsDown)}</div>
        <button type="button" className="pad-key home" onClick={m.home}><House size={20} /><b>回原點</b></button>
      </div>
      <Steps label="步距" unit="mm" value={m.step} onChange={m.setStep} />
      <Speed value={m.speed} onChange={m.setSpeed} />
    </>
  );
}

function SuctionPane({ m }) {
  const button = (action, name, Icon) => (
    <button type="button" className={`blow ${m.row.suction === action && action !== "off" ? "now" : ""}`} aria-disabled={m.busy || undefined} onClick={() => m.suction(action)}><Icon size={30} /><strong>{name}</strong></button>
  );
  return (
    <>
      <div className="blows">{button("on", "吸", CircleDot)}{button("off", "關", CircleOff)}{button("blow", "吹", Wind)}</div>
      <p className="tip"><Eye size={18} />{m.row.suction === "unknown" ? "吸盤開著或關著不確定：先按「關」" : "有沒有吸到，要看現場"}</p>
    </>
  );
}

function JointsPane({ m }) {
  return (
    <>
      <div className="with-read">
        <div className="seg full" role="group" aria-label="怎麼送">
          <button type="button" aria-pressed={!m.whole} onClick={() => m.setWhole(false)}>一次一軸</button>
          <button type="button" aria-pressed={m.whole} onClick={() => m.setWhole(true)}>六軸一起</button>
        </div>
        {m.whole && <button type="button" className="soft" disabled={m.busy || !m.ready} onClick={m.readPose}><RefreshCw size={16} />讀目前</button>}
      </div>
      <div className="joints">
        {JOINT_IDS.map((id, index) => {
          const [min, max] = LIMITS[m.arm].joints[id], value = m.draft[index];
          const picked = (sign) => !m.whole && m.joint?.index === index && m.joint.sign === sign;
          const press = (sign) => (m.whole ? m.setDraft(index, Math.round(((Number(value) || 0) + sign * (Number(m.turn) || 0)) * 100) / 100) : m.setJoint(index, sign));
          const off = m.whole && !(Number(value) >= min && Number(value) <= max && String(value).trim() !== "");
          return (
            <div className="joint" key={id} title={`${min}～${max}°`}>
              <b>{id}</b>
              <button type="button" aria-label={`${id} 減`} aria-pressed={m.whole ? undefined : picked(-1)} onClick={() => press(-1)}><Minus size={18} /></button>
              {m.whole ? <input type="number" value={value} aria-label={`${id} 角度`} className={off ? "bad" : ""} onChange={(event) => m.setDraft(index, event.target.value)} />
                : <span className="track"><i style={{ left: `${Math.min(100, Math.max(0, ((m.row.pose[index] - min) / (max - min)) * 100))}%` }} /></span>}
              <button type="button" aria-label={`${id} 加`} aria-pressed={m.whole ? undefined : picked(1)} onClick={() => press(1)}><Plus size={18} /></button>
            </div>
          );
        })}
      </div>
      <Steps label="每次" unit="°" value={m.turn} onChange={m.setTurn} />
      <Speed value={m.speed} onChange={m.setSpeed} unit="°/秒" />
    </>
  );
}

function XyzPane({ m }) {
  if (!m.canXyz) return <div className="shut-pane"><span><Lock size={30} /></span><strong>{ARM_NAMES[m.arm]}的第 4 關</strong><p>通過後才能用</p></div>;
  const where = { x: "順著皮帶", y: "從鐵邊內側", z: "離皮帶高" };
  const show = (value) => (Number.isFinite(value) ? value.toFixed(1) : "—");
  return (
    <>
      <div className="xyz">
        {["x", "y", "z"].map((axis) => (
          <label key={axis}><b>{axis.toUpperCase()}</b><input type="number" value={m.target[axis]} onChange={(event) => m.setTarget(axis, event.target.value)} aria-label={`世界 ${axis.toUpperCase()}`} /><small>{where[axis]}</small></label>
        ))}
      </div>
      <div className="convert"><span>世界</span><ArrowRight size={18} /><ArmIcon size={20} /><b>X {show(m.robot.x)}</b><b>Y {show(m.robot.y)}</b><b>Z {show(m.robot.z)}</b></div>
      {m.rough && <p className="tip">這一組還沒量：位置只是大概</p>}
      <Speed value={m.speed} onChange={m.setSpeed} />
    </>
  );
}

export function ManualTool({ m, onClose, onDynamic, box }) {
  const name = ARM_NAMES[m.arm];
  const sureMove = m.sure.move;
  let main = null;
  if (m.busy) main = { label: m.row.home === "busy" ? "回原點中" : m.row.moving ? "移動中" : "等一下", busy: true };
  else if (m.tab === "move") main = m.dir ? { label: `走 ${m.dir} ${m.step} mm`, icon: Move3d } : { label: "先點箭頭", icon: Move3d, wait: true };
  else if (m.tab === "joints") main = m.whole ? { label: "六軸一起送", icon: RotateCw } : m.joint ? { label: `轉 ${JOINT_IDS[m.joint.index]} ${m.joint.sign > 0 ? "+" : "-"}${m.turn}°`, icon: RotateCw } : { label: "選一軸", icon: RotateCw, wait: true };
  else if (m.tab === "xyz" && m.canXyz) main = m.seen ? { label: "移動到這裡", icon: Move3d } : { label: "看預覽", icon: Eye };
  if (main && !main.busy) main = { ...main, onClick: m.go, wait: main.wait || (m.ready && !sureMove && !(m.tab === "xyz" && !m.seen)) };
  return (
    <ToolCard id="manual" icon={Gamepad2} name="手動" onClose={onClose} box={box} extra={(
      <div className="arm-pick" role="group" aria-label="選手臂">
        {["left", "right"].map((id) => <button type="button" key={id} className={`arm-${id}`} aria-pressed={m.arm === id} disabled={m.busy} onClick={() => m.setArm(id)}><ArmIcon size={20} />{ARM_NAMES[id]}</button>)}
      </div>
    )}>
      {m.running ? (
        <div className="shut-pane"><span><Lock size={30} /></span><strong>動態運轉中</strong><p>結束後才能手動</p><button type="button" className="soft" onClick={onDynamic}>看動態</button></div>
      ) : (
        <>
          <div className="tabs" role="tablist" aria-label="手動">
            {TABS.map(([id, label]) => <button type="button" role="tab" key={id} aria-selected={m.tab === id} onClick={() => m.setTab(id)}>{label}{id === "xyz" && !m.canXyz && <Lock size={12} />}</button>)}
          </div>
          <div className="tool-body" role="tabpanel">
            {m.tab === "move" && <MovePane m={m} />}
            {m.tab === "suction" && <SuctionPane m={m} />}
            {m.tab === "joints" && <JointsPane m={m} />}
            {m.tab === "xyz" && <XyzPane m={m} />}
          </div>
          {!(m.tab === "xyz" && !m.canXyz) && (
            <footer>
              {!m.busy && !m.problem && m.note && <p className="why" role="alert"><AlertTriangle size={18} />{reason(m.note, name)}</p>}
              {m.tab === "suction"
                ? <Confirm check={AIR} on={m.sure.suction} onToggle={() => m.toggle("suction")} nudge={m.nudge} />
                : <Confirm check={PEOPLE} on={sureMove} onToggle={() => m.toggle("move")} nudge={m.nudge} />}
              {/* 會超出範圍就沒有按鈕可按，原地說明為什麼 */}
              {!m.busy && m.problem ? <p className="why block" role="alert"><AlertTriangle size={20} />{reason(m.problem, name)}</p> : main && <MainButton {...main} />}
            </footer>
          )}
        </>
      )}
    </ToolCard>
  );
}

/** 固定顯示：手臂狀態、XYZ、六軸。移動中讀不到，停下才更新。 */
export function Readout({ m }) {
  const { row, at } = m;
  const known = row.link === "on" && row.home === "yes", moving = Boolean(row.moving) || row.home === "busy";
  const [word, tone] = m.running ? ["動態中", "busy"] : row.link === "lost" ? ["斷線", "fail"] : row.home === "fail" ? ["停在半路", "fail"] : moving ? [row.home === "busy" ? "回原點中" : "移動中", "busy"]
    : known ? [{ on: "吸著", blow: "吹氣中", off: "停好了", unknown: "吸盤不確定" }[row.suction], "ok"] : ["沒連好", "idle"];
  const text = (value, unit) => (known ? `${(Math.round(value * 10) / 10 + 0).toFixed(1)}${unit}` : "—");
  return (
    <div className={`readout ${moving || m.running ? "stale" : ""}`} aria-label={`${ARM_NAMES[m.arm]}目前位置`}>
      <div className="read-state"><span className={`arm-${m.arm}`}><ArmIcon size={20} />{ARM_NAMES[m.arm]}</span><em className={tone}>{word}</em></div>
      <dl>{["x", "y", "z"].map((axis) => <div className="wide" key={axis}><dt>{axis.toUpperCase()}</dt><dd>{text(at[axis], "")}</dd></div>)}
        {JOINT_IDS.map((id, index) => <div key={id}><dt>{id}</dt><dd>{text(row.pose[index], "°")}</dd></div>)}</dl>
    </div>
  );
}
