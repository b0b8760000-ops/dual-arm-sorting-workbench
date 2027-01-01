import { AlertTriangle, ArrowLeftToLine, ArrowRight, ArrowRightToLine, Check, CircleOff, Eye, LoaderCircle, Minus, PackageX, Play, Plus, RotateCcw, Square, Target, X } from "lucide-react";
import { laneById } from "../scene/layout.js";
import { STAGE } from "../flow/show-view.js";
import { STEPS } from "../flow/steps.js";
import { LANE_IDS, PRODUCTS, RUNS } from "../flow/targets.js";
import { CheckCard, tapProps } from "./Card.jsx";
import { ProductIcon } from "./icons.jsx";
import { ARM_NAMES, LANE_NAMES, MISSED, PEOPLE, PRODUCT_NAMES, reason, TURNING, VERDICTS, WRONG } from "./words.js";

const START = { look: "只看判定", right: "空跑一件", left: "空跑一件", box: "空跑到盒子", live: "開始實吸", mix: "開始混放" };
const LACKS = { good: "好品", right: "右臂瑕疵", left: "左臂瑕疵", tape: "立可帶", eraser: "橡皮擦" };
const NAMES = Object.fromEntries(STEPS.dynamic.map((one) => [one.id, one.name]));

/** 主按鈕、旁邊的按鈕、原因。running 時一定有「結束」。 */
export function dynamicPlan(d) {
  const { phase, step, actions, job } = d, why = job.note ? reason(job.note, "") : null;
  const wait = !d.people || !d.turning;
  const danger = step !== "look"; // 只看的時候手臂不動
  const finish = { label: "結束", icon: Square, onClick: actions.end };
  if (phase === "ending") return { danger, main: { label: "做完手上這件", busy: true } };
  if (phase === "orphan") return { danger: true, main: finish };
  if (phase === "ask") return { danger: true, main: { label: "吸到，也進盒了", icon: Check, onClick: () => actions.answer("ok") }, extra: [{ label: "沒吸到", icon: CircleOff, onClick: () => actions.answer("missed") }, { label: "沒進盒", icon: PackageX, onClick: () => actions.answer("fell") }, finish] };
  if (phase === "run") {
    const stuck = d.stopped ? `${ARM_NAMES[d.stopped.arm]}停住了：按結束，再重新連線` : d.broken ? "資料中斷：等它回來，或按結束" : null;
    const slip = step === "live" ? Object.entries(d.got).at(-1) : null;
    return { why: why || stuck || (slip && slip[1] !== "ok" ? WRONG[slip[1]] || WRONG.seen : null), danger, main: finish, extra: step === "mix" && d.row.length ? [{ label: "剛才那件錯了", icon: X, onClick: actions.broke }] : [] };
  }
  if (phase === "feel") return { main: { label: "剛好", icon: Target, onClick: actions.exact }, extra: [{ label: "太早", icon: ArrowLeftToLine, onClick: () => actions.feel("early") }, { label: "太晚", icon: ArrowRightToLine, onClick: () => actions.feel("late") }] };
  if (phase === "adjust") return d.quick ? { why: "和上次不一樣：重做這一關", main: { label: "重做這一關", icon: RotateCcw, onClick: actions.redo }, extra: [{ label: "看錯了", icon: Eye, onClick: () => actions.feel(null) }] }
    : { main: { label: `改成 ${d.fresh.toFixed(2)} 秒`, icon: Check, onClick: actions.adopt }, extra: [{ label: "看錯了", icon: Eye, onClick: () => actions.feel(null) }] };
  if (phase === "failed") return { why: WRONG[d.failed?.kind || d.rows.map((one) => d.got[one.expect.id]).find((kind) => kind !== "ok")] || WRONG.seen, main: { label: "再試一次", icon: RotateCcw, onClick: actions.again }, extra: d.quick ? [{ label: "重做這一關", icon: RotateCcw, onClick: actions.redo }] : [] };
  if (phase === "review") {
    if (step === "look") return { main: { label: "都對，下一步", icon: ArrowRight, onClick: actions.keep } };
    if (step === "box") return { main: { label: "都走到盒子上方", icon: Check, onClick: actions.keep } };
    if (step === "live") return { main: { label: "存好，換混放", icon: ArrowRight, onClick: actions.keep } };
    return { main: { label: `${d.row.length} 件都對`, icon: Check, onClick: actions.keep }, extra: [{ label: "有一件不對", icon: X, onClick: actions.badMix }] };
  }
  const left = d.todo.length;
  return { why, danger, main: { label: step === "box" && left < RUNS.box.length ? `補 ${left} 件` : START[step], icon: Play, onClick: actions.start, wait } };
}

/** 這一件走到哪了。 */
function doing(d, item) {
  if (!item) return "等它進鏡頭";
  if (!item.verdict) return "鏡頭正在看";
  if (item.result === "missed") return MISSED[item.reason] || MISSED.unknown;
  if (item.verdict !== "defect" || !item.arm) return VERDICTS[item.verdict];
  return { [STAGE.plan]: "算好時間了", [STAGE.align]: "手臂對準", [STAGE.wait]: "等它過來", [STAGE.down]: "下降", [STAGE.carry]: "送去盒子", [STAGE.drop]: "放下", [STAGE.back]: "做完了" }[item.steps.at(-1)?.name] || VERDICTS.defect;
}

function Piece({ expect, item, kind, d }) {
  return (
    <li className={kind === "ok" ? "right" : kind ? "wrong" : item ? "now" : ""}>
      <ProductIcon product={expect.product} bad={expect.bad} size={46} /><small>{LANE_NAMES[expect.lane]}</small>
      <strong>{kind === "ok" ? <Check size={15} strokeWidth={4} /> : kind ? <X size={15} strokeWidth={4} /> : null}{d.own ? doing(d, item) : expect.bad ? "放瑕疵品" : "放好品"}</strong>
    </li>
  );
}

/** 早晚：拖一下差幾 mm，看到新的提前量。 */
function Adjust({ d }) {
  const late = d.feel === "late", old = d.mine.lead[d.step], spot = 50 + (late ? 1 : -1) * d.mm * 1.05;
  return (
    <section className="panel adjust">
      <div className="gap-view" aria-hidden="true"><i className="belt" /><i className="cup" /><span style={{ left: `${spot}%` }}><ProductIcon product="eraser" bad size={70} /></span><small>皮帶往這邊 →</small></div>
      <div className="gap-row"><button type="button" className="icon-button" aria-label="少 1 mm" onClick={() => d.actions.mm(Math.max(1, d.mm - 1))}><Minus size={18} /></button>
        <input type="range" min="1" max="40" value={d.mm} aria-label="差幾 mm" onChange={(event) => d.actions.mm(Number(event.target.value))} />
        <button type="button" className="icon-button" aria-label="多 1 mm" onClick={() => d.actions.mm(Math.min(40, d.mm + 1))}><Plus size={18} /></button>
        <b>差 {d.mm} mm</b><small>提前 {old.toFixed(2)} → <strong>{d.fresh.toFixed(2)}</strong> 秒</small></div>
    </section>
  );
}

/** 四道 × 兩種物品；答完可以點一格改成「不對」。 */
function BoxScore({ d }) {
  const asking = ["review", "failed"].includes(d.phase);
  return (
    <table className="score">
      <thead><tr><td />{LANE_IDS.map((lane) => <th key={lane} scope="col"><i style={{ background: laneById[lane].color }} />{LANE_NAMES[lane]}</th>)}</tr></thead>
      <tbody>{PRODUCTS.map((product) => (
        <tr key={product}><th scope="row"><ProductIcon product={product} bad size={34} /><span className="sr">{PRODUCT_NAMES[product]}</span></th>
          {LANE_IDS.map((lane) => {
            const id = RUNS.box.find((one) => one.lane === lane && one.product === product).id, row = d.rows.find((one) => one.expect.id === id);
            const kind = d.got[id] || (d.running ? row?.kind : null), now = d.running && !kind && row?.item, name = `${LANE_NAMES[lane]}${PRODUCT_NAMES[product]}`;
            const inside = kind === "ok" ? <Check size={18} strokeWidth={4} /> : kind ? <X size={18} strokeWidth={4} /> : now ? <LoaderCircle size={16} className="spin" /> : null;
            return <td key={lane} className={kind === "ok" ? "good" : kind ? "bad" : now ? "now" : ""}>{asking && kind ? <button type="button" aria-label={`${name}：${kind === "ok" ? "走到了，點一下改成不對" : "不對，點一下改回來"}`} onClick={() => d.actions.flip(id)}>{inside}</button> : <span aria-label={`${name}：${kind === "ok" ? "走到了" : kind ? "不對" : now ? "進行中" : "還沒"}`}>{inside}</span>}</td>;
          })}</tr>
      ))}</tbody>
    </table>
  );
}

export function DynamicCards({ d, progress }) {
  const { phase, step } = d, marks = progress.stages.dynamic.steps;
  const minis = d.quick ? null : (
    <ol className="minis eight">{STEPS.dynamic.map((one, index) => <li key={one.id} className={marks[one.id] ? "done" : one.id === step ? "now" : ""} aria-current={one.id === step ? "step" : undefined} title={one.name}>{marks[one.id] ? <Check size={14} strokeWidth={4} /> : index + 1}{one.id === step && <small>{one.name}</small>}</li>)}</ol>
  );
  if (phase === "orphan") return <div className="cards"><section className="panel say"><div className="say-icon"><LoaderCircle size={34} className="spin" /></div><strong>動態還在運轉</strong><small>網頁關掉它也不會停</small></section></div>;
  const list = d.own && d.rows.length ? d.rows : d.todo.slice(0, step === "live" ? 1 : 8).map((expect) => ({ expect, item: null, kind: null }));
  const go = phase === "ready" && !d.busy ? d.actions.start : null, tap = tapProps(go, START[step]), can = go ? "tap" : "", mark = go && <i className="tap-mark"><Play size={14} fill="currentColor" /></i>; // 還沒開始：點面板就開始
  let body;
  if (phase === "adjust" && !d.quick) body = <Adjust d={d} />;
  else if (phase === "feel" || phase === "adjust") body = (
    <section className="panel say wide"><div className="say-icon"><Eye size={32} /></div><strong>{d.quick ? `${ARM_NAMES[step]}：吸盤有沒有對準？` : "吸盤有沒有對準物品？"}</strong>
      <small>已停在碰到的那一刻{d.lateMs !== null && `　指令差 ${Math.round(d.lateMs)} ms`}{d.offset !== null && `　左右差 ${Math.abs(d.offset).toFixed(1)} mm`}</small></section>
  );
  else if (step === "box") body = <section className={`panel ${can}`} {...tap}>{mark}<BoxScore d={d} /></section>;
  else if (step === "mix") {
    const count = d.row.length;
    body = <section className={`panel streak ${can}`} {...tap}>{mark}<div><b>{count}</b><small>/ {d.need} 件</small></div><ol aria-label={`連續對 ${count} 件`}>{Array.from({ length: d.need }, (_, index) => { const item = d.row[index]; return <li key={index} className={item ? "ok" : ""}>{item ? <ProductIcon product={item.product} bad={item.verdict === "defect"} size={30} /> : index + 1}</li>; })}</ol>
      {d.wrong && !count && <small className="broke"><AlertTriangle size={15} />第 {d.wrong.id} 件{d.wrong.verdict === "unknown" ? "沒看清楚" : MISSED[d.wrong.reason] || "不對"}，從頭算</small>}
      {count > 0 && d.lacks.length > 0 && <small className="lacks">還要有{d.lacks.map((one) => LACKS[one]).join("、")}</small>}</section>;
  } else if (step === "live") {
    const now = d.current && d.own ? d.current : list[0];
    body = (
      <>
        {phase !== "review" && now && <section className={`panel say ${can}`} {...tap}>{mark}<div className="say-icon"><ProductIcon product={now.expect.product} bad={now.expect.bad} size={64} /></div><strong>{phase === "ask" ? "有沒有吸到、進盒？" : `${phase === "run" ? "放" : "先放"}${now.expect.bad ? "瑕疵" : "好的"}${PRODUCT_NAMES[now.expect.product]}`}</strong><small>{phase === "run" && now.item ? doing(d, now.item) : LANE_NAMES[now.expect.lane]}</small></section>}
        <section className="panel"><ol className="live-list">{RUNS.live.map((one) => <li key={one.id} className={d.got[one.id] === "ok" ? "ok" : now?.expect.id === one.id ? "now" : ""} title={`${LANE_NAMES[one.lane]}${one.bad ? "瑕疵" : "好的"}${PRODUCT_NAMES[one.product]}`}><ProductIcon product={one.product} bad={one.bad} size={38} />{d.got[one.id] === "ok" ? <Check size={15} strokeWidth={4} /> : <small>{LANE_NAMES[one.lane]}</small>}</li>)}</ol></section>
      </>
    );
  } else body = <section className={`panel ${can}`} {...tap}>{mark}<ol className="pieces">{list.map((one) => <Piece key={one.expect.id} {...one} d={d} />)}</ol>{["right", "left"].includes(step) && <div className="lead-now"><small>{ARM_NAMES[step]}提前</small><b>{d.lead[step].toFixed(2)}</b><small>秒</small></div>}</section>;
  return (
    <>
      {minis || <em className="chip off">快速核對　{NAMES[step]}</em>}
      <div className="cards">
        {body}
        {phase === "ready" && <><CheckCard check={TURNING} on={d.turning} onToggle={d.actions.turning} nudge={d.job.nudge} /><CheckCard check={PEOPLE} on={d.people} onToggle={d.actions.people} nudge={d.job.nudge} /></>}
      </div>
    </>
  );
}
