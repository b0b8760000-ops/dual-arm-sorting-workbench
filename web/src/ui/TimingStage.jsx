import { useEffect, useState } from "react";
import { AlertTriangle, ArrowDownToLine, Camera, Check, DoorOpen, Flag, Keyboard, LoaderCircle, OctagonAlert, Play, Plus, RefreshCw, RotateCcw, Timer, Undo2, X } from "lucide-react";
import { NumberField } from "./NumberField.jsx";
import { ARMS, EXIT_X } from "../scene/layout.js";
import { STEPS } from "../flow/steps.js";
import { kindOf, TIMED } from "../flow/use-timing.js";
import { ArmIcon, ProductIcon } from "./icons.jsx";
import { Confirm, StageCard } from "./StageCard.jsx";
import { ARM_NAMES, LANE_NAMES, PEOPLE, reason, TURNING } from "./words.js";

const ICONS = { belt: RefreshCw, right: ArmIcon, left: ArmIcon };
const NAMES = { belt: "皮帶", right: ARM_NAMES.right, left: ARM_NAMES.left };
const show = (part, value) => (kindOf(part) === "belt" ? value.toFixed(1) : value.toFixed(2));
const unit = (part) => (kindOf(part) === "belt" ? "mm/秒" : "秒");

function plan(m) {
  const { actions, job, judged } = m, why = job.note ? reason(job.note, NAMES[m.part]) : null;
  const turning = <Confirm key="t" check={TURNING} icon={RefreshCw} on={m.turning} onToggle={actions.turning} nudge={job.nudge} />;
  const people = <Confirm key="p" check={PEOPLE} icon={DoorOpen} on={m.people} onToggle={actions.people} nudge={job.nudge} />;
  // 碼表：開始 → 到了。快速核對也用同一個
  const watchOn = { main: { label: "到了", icon: Flag, onClick: actions.arrive, big: true }, extra: [{ label: "取消", icon: X, onClick: actions.cancel }] };
  const watchOff = (label) => ({ why, confirm: turning, main: { label, icon: Play, onClick: actions.begin, wait: !m.turning, big: true } });
  if (m.lap) return watchOn;
  if (m.quick) {
    if (m.running) return { main: { label: `量${NAMES[m.part]}`, busy: true } };
    if (m.matched) return { main: { label: "一樣，沿用", icon: Check, onClick: actions.finish } };
    if (m.mismatch) return { why: `${NAMES[m.mismatch]}和上次差太多：再核對，或重做這一關`, main: { label: "重做這一關", icon: RotateCcw, onClick: actions.redo }, extra: [{ label: "再核對", icon: RotateCcw, onClick: actions.recheck }] };
    if (!m.again.belt) return watchOff("開始");
    return { why, confirm: people, main: { label: "量兩臂", icon: Play, onClick: actions.compare, wait: !m.people } };
  }
  if (m.running) return { main: { label: `第 ${m.now + 1} 趟`, busy: true } };
  const last = m.trials.length ? [{ label: "上一趟不算", icon: Undo2, onClick: actions.dropLast }] : [];
  if (m.step === "belt") {
    if (m.busy) return { main: { label: "鏡頭看著", busy: true } };
    if (m.typing) return { why, main: { label: "用這個帶速", icon: Check, onClick: actions.useTyped, wait: !Number.isFinite(m.typed) }, extra: [{ label: "改用碼表", icon: Timer, onClick: () => actions.type(false) }] };
    if (judged.pass) return { why, main: { label: "存起來", icon: Check, onClick: actions.keep }, extra: [...(judged.odd !== null ? [{ label: `重量第 ${judged.odd + 1} 趟`, icon: RotateCcw, onClick: actions.dropOdd }] : last), { label: "再 1 趟", icon: Plus, onClick: actions.begin }] };
    return { ...watchOff(`開始第 ${m.trials.length + 1} 趟`), extra: m.trials.length ? last : [{ label: "已知帶速", icon: Keyboard, onClick: () => actions.type(true) }] };
  }
  const confirm = people, wait = !m.people;
  if (judged.pass) return { main: { label: "很穩，存起來", icon: Check, onClick: actions.keep }, extra: last };
  if (m.trials.length >= m.need) {
    if (judged.odd !== null) return { why: `第 ${judged.odd + 1} 趟怪怪的：手臂路上有沒有東西`, confirm, main: { label: `重量第 ${judged.odd + 1} 趟`, icon: RotateCcw, onClick: actions.odd, wait } };
    return { why: "忽快忽慢：等手臂暖機、看氣管有沒有拉到", confirm, main: { label: "全部重量", icon: RotateCcw, onClick: actions.all, wait } };
  }
  return { why, confirm, main: { label: m.trials.length ? "接著量" : `量 ${m.need} 趟`, icon: Play, onClick: actions.start, wait }, extra: last };
}

/** 碼表上的秒數。 */
function Clock({ from }) {
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => { const timer = setInterval(() => setNow(performance.now()), 100); return () => clearInterval(timer); }, [from]);
  return Math.max(0, (now - from) / 1000).toFixed(1);
}

/** 尺上兩個記號、橡皮擦從第一個走到第二個。 */
function BeltWatch({ m }) {
  const { actions } = m;
  if (m.typing) return <label className="belt-type"><span>帶速</span><NumberField label="帶速" unit="mm/秒" value={m.typed} onChange={actions.typed} step={0.1} autoFocus /></label>;
  return (
    <div className="belt-watch">
      <div className={`gates ${m.lap ? "on" : ""}`} aria-hidden="true"><i data-word="起" /><span><ProductIcon product="eraser" size={34} /></span><i data-word="到" /></div>
      <div className="lap-row"><label><span>兩個記號離</span><NumberField label="兩個記號離多遠" unit="mm" value={m.distance} onChange={actions.distance} step={50} disabled={Boolean(m.lap)} /></label>
        <b className={m.lap ? "live" : ""}>{m.lap ? <Clock from={m.lap.at} /> : m.trials.length ? m.trials.at(-1).seconds.toFixed(1) : "0.0"}<small>秒</small></b></div>
    </div>
  );
}

/** 每一趟一個點，綠帶是「夠穩」的範圍；跑出去的變紅。 */
function Dots({ m }) {
  const { judged, values, part } = m, count = Math.max(m.need, values.length), W = 420, H = 150, left = 54, base = H - 24, top = 14;
  const mid = judged.mid ?? 1, room = judged.mid ? judged.high - judged.mid : 1;
  const far = Math.max(room * 1.7, ...values.map((value) => Math.abs(value - mid) * 1.2));
  const y = (value) => (top + base) / 2 - ((value - mid) / far) * ((base - top) / 2), x = (index) => left + ((index + 0.5) * (W - left - 8)) / count;
  return (
    <svg className="trials" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={values.length ? `量了 ${values.length} 趟：${values.map((value) => show(part, value)).join("、")} ${unit(part)}` : "還沒量"}>
      <rect x={left} y={judged.mid ? y(judged.high) : (top + base) / 2 - 22} width={W - left - 4} height={judged.mid ? y(judged.low) - y(judged.high) : 44} rx="8" className="band" />
      {judged.mid && <><line x1={left} x2={W - 4} y1={y(mid)} y2={y(mid)} className="mid" /><text x={left - 8} y={y(mid) + 5} className="axis">{show(part, mid)}</text></>}
      {Array.from({ length: count }, (_, index) => {
        const value = values[index], out = judged.enough && judged.out.includes(index) && (judged.odd === null || judged.odd === index);
        return (
          <g key={index} className={value === undefined ? (m.now === index ? "now" : "none") : out ? "out" : "in"}>
            {value !== undefined && <title>{`第 ${index + 1} 趟：${show(part, value)} ${unit(part)}`}</title>}
            <circle cx={x(index)} cy={value === undefined ? (top + base) / 2 : y(value)} r={value === undefined ? 6 : 8} />
            {out && <text x={x(index)} y={y(value) + (value > mid ? 25 : -14)} className="value">{show(part, value)}</text>}
            <text x={x(index)} y={H - 4} className="no">{index + 1}</text>
          </g>
        );
      })}
    </svg>
  );
}

/** 時間軸：物品離開鏡頭後幾秒到吸取線、手臂要提早多久下降、整圈做完是幾秒。 */
export function TimeAxis({ belt, arms, now }) {
  const W = 420, left = 46, end = 46, x = (sec) => left + (sec / end) * (W - left - 6), rowH = 42;
  const rows = ["right", "left"].map((id) => {
    const reach = belt ? (ARMS[id].pickX - EXIT_X) / belt : null, own = arms?.[id];
    return { id, reach, down: own?.descend ?? null, cycle: own?.cycle ?? null };
  });
  return (
    <svg className="time-axis" viewBox={`0 0 ${W} ${rowH * 2 + 22}`} role="img" aria-label={rows.map((row) => `${ARM_NAMES[row.id]}：${row.reach ? `物品 ${row.reach.toFixed(1)} 秒後到` : "還沒量皮帶"}${row.down ? `，下降 ${row.down.toFixed(2)} 秒、一圈 ${row.cycle.toFixed(1)} 秒` : ""}`).join("；")}>
      {[0, 10, 20, 30, 40].map((sec) => <g key={sec}><line x1={x(sec)} x2={x(sec)} y1="2" y2={rowH * 2 + 2} className="tick" /><text x={x(sec)} y={rowH * 2 + 18} className="sec">{sec}{sec === 40 ? " 秒" : ""}</text></g>)}
      {rows.map(({ id, reach, down, cycle }, index) => {
        const y = index * rowH + 9, at = reach ?? (id === "right" ? 20 : 26), start = at - (down ?? 1);
        return (
          <g key={id} className={now === id ? "now" : ""}>
            <text x="0" y={y + 17} className={`who arm-${id}`}>{ARM_NAMES[id]}</text>
            <rect x={x(0)} y={y} width={x(at) - x(0)} height="24" rx="7" className={reach ? "ride" : "blank"} />
            {reach && <text x={(x(0) + x(start)) / 2} y={y + 17} className="in">皮帶送 {reach.toFixed(1)} 秒</text>}
            <rect x={x(start)} y={y} width={x(start + (cycle ?? 11)) - x(start)} height="24" rx="7" className={down ? `turn arm-${id}` : "blank"} />
            {down && <><rect x={x(start)} y={y} width={Math.max(5, x(at) - x(start))} height="24" rx="4" className="fall" /><text x={(x(at) + x(start + cycle)) / 2} y={y + 17} className="in">一圈 {cycle.toFixed(1)}</text></>}
          </g>
        );
      })}
    </svg>
  );
}

export function TimingStage({ m, progress, box }) {
  if (!m.step) return null;
  const steps = m.quick ? null : STEPS.timing.map((one) => ({ id: one.id, name: one.name, icon: ICONS[one.id], done: Boolean(progress.stages.timing.steps[one.id]), now: one.id === m.step }));
  const arms = m.quick ? m.data.arms : { ...m.data?.arms, ...(m.step !== "belt" && m.judged.mid && !m.running ? { [m.step]: { descend: m.judged.mid, cycle: m.trials.at(-1).cycle } } : {}) };
  const belt = m.quick ? m.data.belt.speed : m.step === "belt" ? (m.running ? null : m.judged.mid) : m.data?.belt?.speed;
  const last = m.values.at(-1);
  return (
    <StageCard icon={m.quick ? Timer : ICONS[m.step]} name={m.quick ? "時間" : { belt: "皮帶多快", right: "右臂多快", left: "左臂多快" }[m.step]} steps={steps} box={box} plan={plan(m)} className="drawn" chip={m.quick ? <em className="chip off">快速核對</em> : null}>
      <div className="tool-body timing">
        {m.quick ? (
          <ul className="again-rows">{m.parts.map((part, index) => {
            const one = m.again[part], Icon = ICONS[part], saved = part === "belt" ? m.data.belt.speed : m.data.arms[part].descend;
            return <li key={part} className={one ? (one.pass ? "ok" : "bad") : m.now === index ? "now" : ""}><Icon size={22} /><strong>{NAMES[part]}</strong><span>上次 {show(part, saved)}</span><b>{one ? show(part, one.value) : m.now === index ? <LoaderCircle size={18} className="spin" /> : "－"}</b><small>{unit(part)}</small>{one && (one.pass ? <Check size={18} strokeWidth={4} /> : <X size={18} strokeWidth={4} />)}</li>;
          })}</ul>
        ) : m.step === "belt" ? null : (
          <div className="measure">
            <div className={`reading ${m.running ? "live" : m.judged.pass ? "ok" : ""}`}>
              <ArrowDownToLine size={34} />
              <b>{m.trials.length ? show(m.step, m.running ? last : m.judged.mid) : "－"}</b><small>{unit(m.step)}</small>
              <em>空走，{LANE_NAMES[TIMED[m.step]]}</em>
            </div>
            <Dots m={m} />
          </div>
        )}
        {m.belting && <BeltWatch m={m} />}
        {m.step === "belt" && !m.typing && (
          <div className="measure">
            <div className={`reading ${m.judged.pass ? "ok" : ""}`}><b>{m.judged.mid ? show("belt", m.judged.mid) : "－"}</b><small>mm/秒</small><em>{m.judged.odd !== null ? <span className="odd"><AlertTriangle size={14} />第 {m.judged.odd + 1} 趟差比較多</span> : `${Math.min(m.trials.length, 9)}/${m.need} 趟`}</em></div>
            <Dots m={m} />
          </div>
        )}
        {m.step === "belt" && !m.typing && !m.lap && <p className="tip camera-says"><button type="button" className="link" onClick={m.actions.peek} disabled={m.busy}><Camera size={15} />鏡頭測一次</button>{m.seen ? <>{show("belt", m.seen)} mm/秒，只當參考</> : "只當參考，不影響結果"}</p>}
        {m.step !== "belt" && !m.belting && <><TimeAxis belt={belt} arms={arms} now={m.part} />
          <p className="tip key-row"><i className="ride" />皮帶送過來<i className="fall" />下降<i className="turn" />走一圈</p></>}
        {(m.quick ? !m.belting : m.step !== "belt") && <p className="warn"><OctagonAlert size={18} />手臂會動，有危險按<b>實體急停</b></p>}
      </div>
    </StageCard>
  );
}
