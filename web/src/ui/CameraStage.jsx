import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ArrowRight, Camera, Check, CircleCheck, LoaderCircle, Pointer, RotateCcw, Rows4, Ruler as RulerIcon, SkipForward, TriangleAlert, X } from "lucide-react";
import { lanesOfLines, LINE_IDS, STANDARD } from "../flow/measure.js";
import { STEPS } from "../flow/steps.js";
import { look } from "../data/look.js";
import { ErrorChart } from "./ErrorChart.jsx";
import { BigError } from "./Errors.jsx";
import { quickAnswer } from "./quick-answer.js";
import { laneColor, Ruler } from "./Ruler.jsx";
import { MainButton, SideButton } from "./Card.jsx";
import { Confirm, StageCard } from "./StageCard.jsx";
import { LiveImage } from "./LiveImage.jsx";
import { DEVICE_NAMES, reason, RULER } from "./words.js";
import { shownY } from "../scene/layout.js";

const STEP_ICONS = { edge: RulerIcon, lanes: Rows4, main: Camera, left: Camera, right: Camera };
const LINE_NAMES = { a: "第 4 道 靠近 0 的邊", b: "第 4、3 道之間", c: "第 3 道 遠離 0 的邊", d: "第 2 道 靠近 0 的邊", e: "第 2、1 道之間", f: "第 1 道 遠離 0 的邊" };
const LENS = 1.6; // 放大鏡：定格影像放大幾倍
const circled = (id) => (/\d/.test(id) ? "①②③④⑤⑥⑦⑧⑨"[Number(id) - 1] : id);
const pointName = (id) => (/\d/.test(id) ? `第 ${id} 點` : `核對點 ${id}`);
const pointSay = (id) => (/\d/.test(id) ? pointName(id) : `${pointName(id)} `); // 英文字母後面空一格再接中文

/** 尺有沒有頂住鐵邊：兩種都能量，圖和 3D 的尺會跟著移。 */
const against = (c) => <Confirm check={RULER} icon={RulerIcon} on={c.ruler} onToggle={c.actions.ruler} free />;
/** 直接打數字的格子：頂住鐵邊時是尺上的讀數，沒頂住時是寬度。 */
const inner = (value) => (value === null ? null : shownY(value));
const sizesOf = ({ ruler, edge }) => (ruler ? [{ id: "near", name: "綠帶從", value: inner(edge.near) }, { id: "far", name: "到", value: inner(edge.far) }]
  : [{ id: "near", name: "鐵邊到綠帶", value: inner(edge.near) }, { id: "wide", name: "綠帶寬", value: edge.near === null || edge.far === null ? null : edge.far - edge.near }]).concat({ id: "total", name: "兩鐵邊間", value: inner(edge.total) });

/** 現在該按什麼、為什麼還不能過。 */
function plan(c) {
  const { actions, job } = c, why = job.note ? reason(job.note, "") : null;
  if (c.step === "edge") {
    const problem = c.edgeProblem, full = [c.edge.near, c.edge.far, c.edge.total].every((one) => one !== null);
    return { why: problem ? reason(problem, "") : why, confirm: against(c),
      main: { label: "記下來", icon: Check, onClick: actions.keepEdge, wait: !full || Boolean(problem) } };
  }
  if (c.step === "lanes") {
    return { why: c.laneProblem ? reason(c.laneProblem, "") : why, confirm: against(c), main: { label: "記下來", icon: Check, onClick: actions.keepLanes, wait: LINE_IDS.some((id) => c.lines[id] === null) || Boolean(c.laneProblem) } };
  }
  if (c.working) return { main: { label: c.working === "photo" ? "拍照中" : "計算中", busy: true } };
  if (!c.shot) return { why, main: { label: "拍一張", icon: Camera, onClick: actions.photo }, extra: c.skippable ? [{ label: "略過", icon: SkipForward, onClick: () => actions.askSkip(true) }] : [] };
  if (c.result) {
    const { pass, blame } = c.result;
    if (c.quick) return quickAnswer({ plan: c.plan, now: c.camera, pass, nameOf: (id) => DEVICE_NAMES[`camera.${id}`], limitOf: (id) => STANDARD.camera[id], maybe: "先看紙有沒有貼對，再看鏡頭有沒有被碰過", words: { keep: "存好，下一台", later: "先核對下一台" }, actions });
    if (pass) {
      const last = c.step === "right";
      return { main: { label: last ? "存好" : "存好，下一台", icon: last ? Check : ArrowRight, onClick: actions.keep } };
    }
    return { why: blame ? `${pointSay(blame.id)}差 ${blame.error.toFixed(1)} mm：把紙貼正，再點一次` : "這些點算不出來：重拍、重點", main: { label: blame ? `${pointSay(blame.id)}重來` : "重拍", icon: RotateCcw, onClick: actions.again } };
  }
  return { why: c.lost ? `${pointName(c.lost.id)}附近沒有十字，再點一次` : why,
    main: c.lost || (c.missing && !c.picked) ? { label: `在照片點 ${circled((c.lost || c.missing).id)}`, icon: Pointer, onClick: job.remind, wait: true } : { label: c.quick ? "核對" : "算誤差", icon: CircleCheck, onClick: actions.solve, wait: Boolean(c.missing) },
    extra: [{ label: "重拍", icon: RotateCcw, onClick: actions.photo }] };
}

/** 鏡頭畫面：直接在上面點十字。游標旁邊有放大鏡；選好的點可以用方向鍵微調。 */
function MarkScreen({ c, onBig, onLoupe }) {
  const hole = useRef(null), glass = useRef(null);
  const [at, setAt] = useState(null);
  const ref = useCallback((node) => { hole.current = node; onBig(c.camera, node); }, [c.camera, onBig]);
  const [wide, high] = c.frame;
  const marking = Boolean(c.shot) && !c.result && !c.working;
  const pixel = (event) => { const rect = hole.current.getBoundingClientRect(); return [((event.clientX - rect.left) / rect.width) * wide, ((event.clientY - rect.top) / rect.height) * high]; };
  /** 放大鏡放哪個角落：避開游標和已經點好的十字。 */
  const corner = (spot) => {
    const rect = hole.current?.getBoundingClientRect();
    if (!rect || !spot) return "ne";
    const w = (146 / rect.width) * wide, h = (146 / rect.height) * high, marks = c.crosses.filter((one) => one.mark).map((one) => one.mark.pixel);
    const inside = ([u, v], side) => (side[1] === "e" ? u > wide - w : u < w) && (side[0] === "n" ? v < h : v > high - h);
    const cost = (side) => (inside(spot, side) ? 100 : 0) + marks.filter((one) => inside(one, side)).length;
    return ["ne", "nw", "se", "sw"].reduce((best, side) => (cost(side) < cost(best) ? side : best));
  };
  const focus = marking && (c.now || c.picked) ? at || c.crosses.find((one) => one.id === c.picked)?.mark?.pixel || null : null;
  useEffect(() => { onLoupe(focus && glass.current ? { element: glass.current, at: focus, zoom: 9 } : null); }, [focus?.[0], focus?.[1], onLoupe]);
  useEffect(() => () => onLoupe(null), [onLoupe]);
  const keys = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
  const place = ([u, v]) => ({ left: `${(u / wide) * 100}%`, top: `${(v / high) * 100}%` });
  return (
    <div className="stage-screen">
      <div className={`stage-hole ${marking && c.now ? "marking" : ""}`} ref={ref} tabIndex={marking ? 0 : -1} role="application" aria-label={`${DEVICE_NAMES[`camera.${c.camera}`]}畫面，${c.now ? `點十字 ${c.now}` : "拍好了"}`}
        onPointerMove={(event) => marking && setAt(pixel(event))} onPointerLeave={() => setAt(null)}
        onClick={(event) => { if (marking && c.now) c.actions.mark(pixel(event)); }}
        onKeyDown={(event) => { const move = keys[event.key]; if (move && c.picked) { event.preventDefault(); setAt(null); c.actions.nudge(...move); } }}>
        {c.shot?.url && <img src={c.shot.url} alt="" draggable="false" />}
        {c.working === "photo" && <i className="flash"><LoaderCircle className="spin" size={34} /></i>}
        {c.crosses.filter((one) => one.mark).map((one) => (
          <button type="button" key={one.id} className={`mark ${c.result ? one.state : one.id === c.picked ? "now" : one.mark.found ? "ok" : "lost"} ${one.mark.pixel[0] > wide * 0.88 ? "flip" : ""}`} style={place(one.mark.pixel)} aria-label={`${pointName(one.id)}，點一下微調`}
            onClick={(event) => { event.stopPropagation(); c.actions.pick(one.id); hole.current?.focus(); }}><b>{one.id}</b></button>
        ))}
        <div className={`loupe ${focus ? "" : "off"} ${corner(focus)}`} ref={glass} aria-hidden="true" style={focus && c.shot?.url ? { backgroundImage: `url(${c.shot.url})`, backgroundSize: `${wide * LENS}px ${high * LENS}px`, backgroundPosition: `${62 - focus[0] * LENS}px ${62 - focus[1] * LENS}px` } : undefined}><i /><i /></div>
        {!c.shot && <LiveImage camera={c.camera} />}
        <em>{[c.shot && "定格", look.picture].filter(Boolean).join("・") || "現在"}</em>
      </div>
    </div>
  );
}

/** 按了略過先問一次：說清楚沒核對的是什麼、什麼時候要補。 */
function SkipAsk({ c }) {
  const name = DEVICE_NAMES[`camera.${c.camera}`], close = () => c.actions.askSkip(false);
  return createPortal(
    <div className="write-back" role="alertdialog" aria-modal="true" aria-label={`略過${name}`} onKeyDown={(event) => { if (event.key === "Escape") close(); }}>
      <section className="write-card skip-ask">
        <header><TriangleAlert size={24} /><strong>略過{name}？</strong></header>
        <ul><li>用載入的數字，<b>沒有核對過</b></li><li>動態夾取：不受影響</li><li>靜態夾取：要先回來補核對</li></ul>
        <footer><MainButton label="確定略過" icon={SkipForward} onClick={c.actions.skip} /><SideButton label="先不要" icon={X} onClick={close} /></footer>
      </section>
    </div>, document.body);
}

export function CameraStage({ c, progress, box, onBig, onLoupe }) {
  const name = c.step === "edge" ? "鐵邊" : c.step === "lanes" ? "四道" : DEVICE_NAMES[`camera.${c.camera}`];
  const ids = c.quick ? ["main", "left", "right"] : STEPS.camera.map((one) => one.id);
  const done = (id) => (c.quick ? Boolean(c.checked[id]?.pass) : Boolean(progress.stages.camera.steps[id]));
  const steps = ids.map((id) => ({ id, icon: STEP_ICONS[id], name: STEPS.camera.find((one) => one.id === id).name, skipped: c.quick && c.checked[id]?.skipped, done: done(id), bad: c.quick && c.checked[id]?.pass === false, now: id === c.step }));
  if (!c.step) return null;
  let body;
  if (c.step === "edge") {
    body = <div className="tool-body"><p className="ask-line">量你的輸送帶，和圖不一樣就改</p><Ruler lines={[...(c.ruler ? [{ id: "near", name: "綠帶靠近 0 的邊", value: c.edge.near }] : []), { id: "far", name: "綠帶遠離 0 的邊", value: c.edge.far }, { id: "total", name: "另一側鐵邊內側", value: c.edge.total }]} edge={c.edge} zero={c.zero} sizes={sizesOf(c)} onSize={c.actions.size} picked={c.pickedLine} onPick={c.actions.pickLine} onChange={c.actions.edge} /></div>;
  } else if (c.step === "lanes") {
    const lanes = Object.entries(lanesOfLines(c.lines)).filter(([, [y0, y1]]) => y0 !== null && y1 !== null && y1 > y0);
    body = <div className="tool-body"><p className="ask-line">由右側往內放 6 條線</p><Ruler lines={LINE_IDS.map((id) => ({ id, name: LINE_NAMES[id], value: c.lines[id] }))} fills={lanes.map(([id, [y0, y1]]) => ({ id, y0, y1, color: laneColor[id], bad: c.laneProblem?.lane === id }))} edge={c.edge} zero={c.zero} picked={c.pickedLine} onPick={c.actions.pickLine} onChange={c.actions.line} /></div>;
  } else {
    const worst = c.result && Math.max(...c.result.checks.map((one) => one.error));
    body = (
      <div className={`stage-two ${c.frame[0] < c.frame[1] ? "tall" : ""}`}>
        <MarkScreen c={c} onBig={onBig} onLoupe={onLoupe} />
        <div className="under">
          <div className="verdict">
          {c.result && Number.isFinite(worst) && <BigError name={`${DEVICE_NAMES[`camera.${c.camera}`]}誤差`} error={worst} limit={c.result.limit} />}
          {c.result && !c.quick
            ? <ErrorChart rows={[...c.result.points.map((one) => ({ ...one, kind: "fit" })), ...c.result.checks.map((one) => ({ ...one, kind: "check", limit: c.result.limit }))]} blame={c.result.blame?.id} />
            : c.result ? <ErrorChart rows={c.result.checks.map((one) => ({ ...one, kind: "check", limit: c.result.limit }))} blame={c.result.pass ? null : "A"} />
              : <ul className="spots" aria-label="十字貼在哪裡，單位 mm">{c.crosses.map((one) => <li key={one.id} className={`${one.id === c.now ? "now" : one.mark ? "done" : ""} ${one.kind}`}><b>{one.id}</b><span>X {one.x}</span><span>Y {shownY(one.y)}</span></li>)}</ul>}
          </div>
          {!c.shot && !c.result && <p className="tip">照位置貼 {c.crosses.length} 張十字紙，Y 從鐵邊內側量</p>}
          {c.result?.points.length > 0 && <p className="tip">只看 A、B：這兩點沒參與計算</p>}
        </div>
      </div>
    );
  }
  return <StageCard icon={STEP_ICONS[c.step]} name={name} steps={steps} box={box} plan={plan(c)} className={c.camera ? "seen" : "drawn"}
    chip={c.quick ? <em className="chip off">快速核對</em> : c.camera && c.shot ? <em className="chip off">{c.count}/{c.crosses.length}</em> : null}>{body}{c.asking && <SkipAsk c={c} />}</StageCard>;
}
