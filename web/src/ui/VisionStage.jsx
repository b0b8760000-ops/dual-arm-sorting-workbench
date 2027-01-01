import { look } from "../data/look.js";
import { LiveImage } from "./LiveImage.jsx";
import { useCallback } from "react";
import { Boxes, Check, Eye, LoaderCircle, Play, RefreshCw, RotateCcw, ScanSearch, ThumbsUp, TriangleAlert, X } from "lucide-react";
import { judgeVerdict } from "../flow/measure.js";
import { STEPS } from "../flow/steps.js";
import { ProductIcon } from "./icons.jsx";
import { Confirm, StageCard } from "./StageCard.jsx";
import { LANE_NAMES, PRODUCT_NAMES, reason, TURNING } from "./words.js";

const STEP_ICONS = { model: Boxes, try: Eye, good: ThumbsUp, bad: TriangleAlert };
const CONF_ROWS = [["item", "物品"], ["eraser", "橡皮擦瑕疵"], ["tape", "立可帶瑕疵"]];
const VERDICTS = { good: "良品", defect: "瑕疵", unknown: "沒看清楚", lane: "在別的道" };

function plan(v) {
  const { actions, job } = v, why = job.note ? reason(job.note, "") : null;
  if (v.step === "model") return { why, main: v.busy ? { label: "載入中", busy: true } : { label: "用這個", icon: Check, onClick: actions.use, wait: !v.chosen } };
  if (v.step === "try") return { why, main: v.busy ? { label: "載入中", busy: true } : { label: "看好了", icon: Check, onClick: actions.seen } };
  if (v.finished) return { main: { label: v.quick || v.step === "bad" ? "都對，存好" : "都對，換瑕疵品", icon: Check, onClick: actions.keep } };
  if (v.running) return { main: { label: "正在看", busy: true } };
  const confirm = <Confirm check={TURNING} icon={RefreshCw} on={v.turning} onToggle={actions.turning} nudge={job.nudge} />;
  if (v.stop) {
    const piece = v.list.find((one) => one.id === v.stop.id), name = `${LANE_NAMES[piece.lane]}的${PRODUCT_NAMES[piece.product]}`;
    return v.stop.kind === "again"
      ? { why: v.got[v.stop.id] === "lane" ? `${name}跑到別的道：放中間，再放一次` : `${name}沒看清楚：擺直，再放一次`, confirm, main: { label: "重放這一件", icon: RotateCcw, onClick: actions.run, wait: !v.turning } }
      : { why: `${name}判錯了：擦乾淨、燈光調好，這組重來`, confirm, main: { label: "這組重來", icon: RotateCcw, onClick: actions.run, wait: !v.turning }, extra: v.quick ? [{ label: "重做這一關", icon: RotateCcw, onClick: actions.redo }] : [] };
  }
  return { why, confirm, main: { label: "開始看", icon: Play, onClick: actions.run, wait: !v.turning } };
}

function Models({ v }) {
  return (
    <div className="tool-body">
      <div className="models" role="group" aria-label="選模型">
        {v.models.map((model) => (
          <button type="button" key={model.id} className="model" aria-pressed={v.chosen === model.id} onClick={() => v.actions.choose(model.id)}>
            <span className="model-name"><Boxes size={20} /><strong>{model.name}</strong>{model.now && <em>現在用的</em>}</span>
            <span className="model-classes">{["tape", "eraser", "defect"].map((id) => {
              const known = model.classes.includes(id);
              return <i key={id} className={known ? "" : "no"}>{id === "defect" ? <ProductIcon product="eraser" bad size={44} /> : <ProductIcon product={id} size={44} />}<small>{PRODUCT_NAMES[id]}{known ? <Check size={13} strokeWidth={4} /> : <X size={13} strokeWidth={4} />}</small></i>;
            })}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

/** 試看：主鏡頭畫面上有框。換模型、拉信心值，畫面馬上跟著變。 */
function Tryout({ v, screen }) {
  return (
    <>
      <div className="stage-screen"><div className="stage-hole" ref={screen}><LiveImage camera="main" every={100} /><em>{["主鏡頭", look.picture].filter(Boolean).join("・")}</em></div></div>
      <div className="under tryout">
        <div className="seg" role="group" aria-label="換模型">{v.models.map((model) => <button type="button" key={model.id} aria-pressed={model.id === v.model} onClick={() => v.actions.swap(model.id)}><Boxes size={16} />{model.name}</button>)}</div>
        {v.conf && v.limits && CONF_ROWS.map(([key, name]) => (
          <label className="line" key={key}><span>{name}</span>
            <input type="range" aria-label={`${name}信心值`} min={v.limits[key][0]} max={v.limits[key][1]} step={0.05} value={v.conf[key]} onChange={(event) => v.actions.conf(key, Number(event.target.value))} />
            <output>{Math.round(v.conf[key] * 100)}%</output></label>
        ))}
        <p className="tip">放幾件過鏡頭：信心值越高越嚴格</p>
      </div>
    </>
  );
}

export function VisionStage({ v, progress, box, onBig }) {
  const screen = useCallback((node) => onBig("main", node), [onBig]);
  if (!v.step) return null;
  const steps = v.quick ? null : STEPS.vision.map((one) => ({ id: one.id, name: one.name, icon: STEP_ICONS[one.id], done: Boolean(progress.stages.vision.steps[one.id]), now: one.id === v.step }));
  const title = v.quick ? "辨識" : { model: "選模型", try: "試看", good: "放好品", bad: "放瑕疵品" }[v.step];
  return (
    <StageCard icon={v.quick ? ScanSearch : STEP_ICONS[v.step]} name={title} steps={steps} box={box} plan={plan(v)} className={v.step === "model" ? "drawn" : "seen"} chip={v.quick ? <em className="chip off">快速核對</em> : null}>
      {v.step === "model" ? <Models v={v} /> : v.step === "try" ? <Tryout v={v} screen={screen} /> : (
        <>
          <div className="stage-screen"><div className="stage-hole" ref={screen}>
            {!v.finished && v.next && <div className="put"><ProductIcon product={v.next.product} bad={v.next.bad} size={48} /><strong>{v.running ? "放" : "先準備"}：{v.next.bad ? "瑕疵" : "好的"}{PRODUCT_NAMES[v.next.product]}<small>{LANE_NAMES[v.next.lane]}</small></strong></div>}
            <LiveImage camera="main" every={100} />
            <em>{["主鏡頭", look.picture].filter(Boolean).join("・")}</em></div></div>
          <div className="under">
            <ol className="pieces">{v.list.map((piece) => {
              const verdict = v.got[piece.id], kind = verdict && judgeVerdict(piece, verdict), now = !verdict && v.next?.id === piece.id;
              return (
                <li key={piece.id} className={kind || (now ? "now" : "")}>
                  <ProductIcon product={piece.product} bad={piece.bad} size={46} /><small>{LANE_NAMES[piece.lane]}</small>
                  <strong>{verdict ? <>{kind === "right" ? <Check size={15} strokeWidth={4} /> : kind === "wrong" ? <X size={15} strokeWidth={4} /> : <TriangleAlert size={15} />}{VERDICTS[verdict]}</> : now && v.running ? <><LoaderCircle className="spin" size={15} />看</> : piece.bad ? "答案：瑕疵" : "答案：良品"}</strong>
                </li>
              );
            })}</ol>
            <p className="tip">物品離開鏡頭後才有判定；帶速先用上次的</p>
          </div>
        </>
      )}
    </StageCard>
  );
}
