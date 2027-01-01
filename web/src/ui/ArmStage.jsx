import { ArrowDown, ArrowDownLeft, ArrowDownRight, ArrowLeft, ArrowRight, ArrowUp, ArrowUpLeft, ArrowUpRight, Box, Check, ChevronsDown, ChevronsUp, CircleCheck, Crosshair, MapPin, Plus, RotateCcw, ScrollText, X } from "lucide-react";
import { STANDARD } from "../flow/measure.js";
import { ARM_PARTS } from "../flow/steps.js";
import { CheckCard, tapProps } from "./Card.jsx";
import { ErrorChart } from "./ErrorChart.jsx";
import { BigError } from "./Errors.jsx";
import { ArmIcon, ProductIcon } from "./icons.jsx";
import { quickAnswer } from "./quick-answer.js";
import { ARM_NAMES, HAND, LANE_NAMES, PEOPLE, PRODUCT_NAMES, reason } from "./words.js";
import { shownY } from "../scene/layout.js";

const PARTS = { points: ["對點", Crosshair], check: ["核對", CircleCheck], height: ["高度", ScrollText], place: ["盒子", Box] };

/** 主按鈕、為什麼還不能過。 */
export function armPlan(a) {
  const { state, actions, part, job, people, hand, busy } = a, { stage, result } = state;
  const why = job.note ? reason(job.note, ARM_NAMES[a.arm]) : null;
  if (stage === "solve") return { main: { label: "計算中", busy: true } };
  if (busy) return { main: { label: "移動中", busy: true } };
  if (part === "points" || part === "check") {
    if (stage === "result") {
      if (a.quick) return quickAnswer({ plan: a.plan, now: a.arm, pass: result.pass, nameOf: (id) => ARM_NAMES[id], limitOf: () => STANDARD.arm.check, maybe: "可能被動過",
        words: { keep: `存好，換${ARM_NAMES[a.plan.next]}`, later: "先核對另一支" }, actions: { ...actions, keep: actions.keepCheck } });
      if (result.pass && part === "points") return { main: { label: "存好", icon: Check, onClick: actions.keepPoints }, extra: a.canAdd ? [{ label: "再加 1 點", icon: Plus, onClick: actions.addPoint }] : [] };
      if (result.pass) return { main: { label: "存好", icon: Check, onClick: actions.keepCheck } };
      const { id, error } = result.blame, name = part === "points" ? `十字 ${id}` : `核對點 ${id}`;
      return { why: `${name} 差 ${error.toFixed(1)} mm：把紙貼正，再對一次`, main: { label: `${name} 重來`, icon: RotateCcw, onClick: actions.again },
        extra: part === "check" ? [{ label: "重新對點", icon: Crosshair, onClick: actions.repoint }] : [] };
    }
    if (stage === "aim") {
      const more = a.crosses.some((one) => one.id !== a.target?.id && !state.recs[one.id]);
      if (a.quick) return { why, main: { label: "十字和高度都對", icon: Check, onClick: actions.aligned }, extra: [{ label: "高度不對", icon: X, onClick: actions.wrongHeight }] };
      return { why, main: { label: more ? "對準了，下一個" : "對準了，看誤差", icon: Check, onClick: actions.aligned } };
    }
    return { why, danger: true, main: { label: `到${part === "points" ? "十字" : "核對點"} ${a.target?.id}`, icon: ArmIcon, onClick: actions.go, wait: !people } };
  }
  if (part === "height") {
    if (stage === "result") return result.pass ? { main: { label: "存好", icon: Check, onClick: actions.keepHeight } }
      : { why: `兩道差 ${result.gap.toFixed(1)} mm（最多 ${result.limit}）：把紙壓平，重量一次`, main: { label: "兩道重量", icon: RotateCcw, onClick: actions.heightAgain } };
    if (stage === "paper") return { why, main: { label: "紙剛好卡住", icon: Check, onClick: actions.snug, wait: !hand } };
    return { why, danger: true, main: { label: `到${LANE_NAMES[a.lane]}`, icon: ArmIcon, onClick: actions.toLane, wait: !people } };
  }
  if (part === "place") {
    if (stage === "result") return { main: { label: "存好", icon: Check, onClick: actions.keepPlace } };
    if (stage === "over") return { why, main: { label: "在盒子正上方", icon: Check, onClick: actions.keepBin } };
    if (stage === "bin") return { why, danger: true, main: { label: `去${PRODUCT_NAMES[a.bin]}盒`, icon: ArmIcon, onClick: actions.toBin, wait: !people } };
    if (a.blocked.length) return { why: `${LANE_NAMES[a.blocked[0]]}搆不到：把黃線移進綠色範圍`, main: { label: "走過吸取點", icon: ArmIcon, onClick: actions.toPick, wait: true } };
    return { why, danger: true, main: { label: "走過吸取點", icon: ArmIcon, onClick: actions.toPick, wait: !people } };
  }
  return { main: { label: "核對中", busy: true } };
}

/** 小步移動：按一下走一步，走完才能再按。方向和 3D 畫面一致。 */
function AimPad({ a, only, sizes }) {
  const key = (dir, name, Icon, area) => <button type="button" className="aim-key" style={{ gridArea: area }} aria-disabled={a.busy || undefined} aria-label={`${name} ${a.size} mm`} onClick={() => a.actions.nudge(dir)}><Icon size={18} /><small>{name}</small></button>;
  return (
    <div className={`aim-pad ${only ? "tall" : a.slant ? "slant" : ""}`}>
      <div className="aim-keys">
        {!only && <>{key("+Y", "往左臂", a.slant ? ArrowUpLeft : ArrowUp, "up")}{key("-X", "上游", a.slant ? ArrowDownLeft : ArrowLeft, "left")}{key("-Y", "往右臂", a.slant ? ArrowDownRight : ArrowDown, "down")}{key("+X", "下游", a.slant ? ArrowUpRight : ArrowRight, "right")}</>}
        {key("+Z", "升", ChevronsUp, "rise")}{key("-Z", "降", ChevronsDown, "sink")}
      </div>
      <div className="seg">{sizes.map((size) => <button type="button" key={size} aria-pressed={a.size === size} onClick={() => a.setSize(size)}>{size}</button>)}<small>mm</small></div>
    </div>
  );
}
const FEEL = { loose: "紙還拉得動", snug: "剛好卡住", tight: "壓太緊" };

function Reach({ a }) {
  const from = 700, span = 460, at = (x) => `${((x - from) / span) * 100}%`, { reach } = a;
  return (
    <div className="reach">
      <div className="reach-bar"><i style={{ left: at(reach.from), width: `${((reach.to - reach.from) / span) * 100}%` }} />
        <input type="range" min={from} max={from + span} step="5" value={a.lineX} aria-label="吸取點 X（mm）" onChange={(event) => a.actions.setX(Number(event.target.value))} /></div>
      <div className="reach-row"><span className="key good">兩道都搆得到</span><strong>吸取點 X {a.lineX}</strong></div>
    </div>
  );
}

function Body({ a }) {
  const { part, state } = a, { stage } = state;
  const lane = stage === "go" && !a.busy ? a.actions.toLane : null, bin = stage === "bin" && !a.busy ? a.actions.toBin : null;
  if (part === "points" || part === "check") {
    if (stage === "result" && state.result.high) return <div className="panel-main"><strong>高度不對</strong><small>這一支要重做</small></div>;
    if (stage === "result") {
      const rows = part === "points" ? state.result.points : state.result.checks;
      return <><ErrorChart rows={rows.map((one) => ({ ...one, kind: part === "points" ? "fit" : "check", limit: state.result.limit }))} blame={state.result.blame?.id} height={110} />
        <BigError name={part === "points" ? "對點誤差" : `${ARM_NAMES[a.arm]}誤差`} error={Math.max(...rows.map((one) => one.error))} limit={state.result.limit} /></>;
    }
    return (
      <>
        <div className="panel-main"><strong>{stage === "aim" ? (a.quick ? "對準十字，離皮帶約 15 mm" : "吸盤對準十字中心") : `吸盤去對 ${a.crosses.length} 個十字`}</strong>
          <ol className="beads">{a.crosses.map((one) => <li key={one.id} className={`${one.state} ${a.canBead(one.id) ? "tap" : ""}`} {...tapProps(a.canBead(one.id) ? () => a.actions.toBead(one.id) : null, `到${part === "points" ? "十字" : "核對點"} ${one.id}`)} title={a.canBead(one.id) ? `移到第 ${one.id} 點` : undefined}>{one.state === "ok" ? <Check size={14} strokeWidth={4} /> : one.id}</li>)}</ol>
          {a.target && <small className="where"><MapPin size={14} />X {a.target.x}　Y {shownY(a.target.y)}</small>}</div>
        {stage === "aim" && <AimPad a={a} sizes={[0.5, 1, 5]} />}
      </>
    );
  }
  if (part === "height") {
    return (
      <>
        <div className="panel-main"><strong>{stage === "paper" ? "墊一張紙，慢慢降" : stage === "result" ? "皮帶高度" : "用紙量皮帶高度"}</strong>
          <div className="values">{a.mine.map((id) => <span key={id} className={state.heights[id] !== undefined ? "done" : id === a.lane ? `now ${lane ? "tap" : ""}` : ""} {...tapProps(id === a.lane ? lane : null, `到${LANE_NAMES[id]}`)}><small>{LANE_NAMES[id]}</small><b>{state.heights[id] !== undefined ? state.heights[id].toFixed(1) : "—"}</b></span>)}
            {stage === "result" && <span className={state.result.pass ? "done" : "bad"}><small>差</small><b>{state.result.gap.toFixed(1)}</b></span>}</div>
          {a.feel && <small className={`feel ${a.feel}`}>模擬：{FEEL[a.feel]}</small>}</div>
        {stage === "paper" && <AimPad a={a} only sizes={[0.2, 0.5, 1]} />}
      </>
    );
  }
  if (part === "place") {
    if (stage === "go") return <Reach a={a} />;
    return (
      <>
        <div className="panel-main"><strong>{stage === "over" ? "看吸盤在不在盒子中間" : stage === "result" ? "兩個盒子都走過了" : "低速走到收集盒"}</strong>
          <div className="values">{["tape", "eraser"].map((id) => <span key={id} className={state.bins[id] ? "done" : id === a.bin ? `now ${bin ? "tap" : ""}` : ""} {...tapProps(id === a.bin ? bin : null, `去${PRODUCT_NAMES[id]}盒`)}><ProductIcon product={id} size={34} /><small>{PRODUCT_NAMES[id]}盒</small>{state.bins[id] && <Check size={15} strokeWidth={4} />}</span>)}</div></div>
        {stage === "over" && <AimPad a={a} sizes={[1, 5, 10]} />}
      </>
    );
  }
  return null;
}

/** 左邊選手臂，中間一張主卡，右邊要人確認的事。 */
export function ArmCards({ a }) {
  const paper = a.state.stage === "paper", asks = !["solve", "result"].includes(a.state.stage);
  const parts = a.quick ? ["check"] : ARM_PARTS;
  return (
    <div className="cards">
      <div className="arm-pick tall" role="group" aria-label="選手臂">
        {["left", "right"].map((id) => {
          const count = parts.filter((part) => a.done(id, part)).length;
          return <button type="button" key={id} className={`arm-${id}`} aria-pressed={a.arm === id} disabled={a.busy} onClick={() => a.setArm(id)}><ArmIcon size={22} />{ARM_NAMES[id]}<small>{count === parts.length ? <Check size={14} strokeWidth={4} /> : a.quick && a.checked[id] ? <X className="no" size={14} strokeWidth={4} aria-label="沒過" /> : `${count}/${parts.length}`}</small></button>;
        })}
      </div>
      {a.part && <section className="panel" aria-label={`${ARM_NAMES[a.arm]}${PARTS[a.part][0]}`}>
        <ol className="minis parts">{parts.map((part) => { const [name, Icon] = PARTS[part], done = a.done(a.arm, part); return <li key={part} className={done ? "done" : part === a.part ? "now" : ""} aria-current={part === a.part ? "step" : undefined}>{done ? <Check size={14} strokeWidth={4} /> : <Icon size={15} />}<small>{name}</small></li>; })}</ol>
        <div className="panel-body"><Body a={a} /></div>
      </section>}
      {a.part && asks && (paper
        ? <CheckCard check={HAND} on={a.hand} onToggle={a.actions.hand} nudge={a.job.nudge} />
        : <CheckCard check={PEOPLE} on={a.people} onToggle={a.actions.people} nudge={a.job.nudge} />)}
    </div>
  );
}
