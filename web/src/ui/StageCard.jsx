import { AlertTriangle, Check, SkipForward, X } from "lucide-react";
import { MainButton, SideButton } from "./Card.jsx";

/** 第 3、6 關的主卡：畫面在中間，下面一個主按鈕。steps 是這一關的小步驟。 */
export function StageCard({ icon: Icon, name, steps, chip, children, plan, box, className = "" }) {
  return (
    <section className={`tool-card stage ${className}`} ref={box} aria-label={name}>
      <header><Icon size={22} /><strong>{name}</strong>{chip}
        {steps && <ol className="minis">{steps.map((step) => (
          <li key={step.id} className={step.skipped ? "skipped" : step.done ? "done" : step.now ? "now" : step.bad ? "bad" : ""} aria-current={step.now ? "step" : undefined} title={step.skipped ? `${step.name}：略過` : step.bad ? `${step.name}：沒過` : step.name}>{step.skipped ? <SkipForward size={14} /> : step.done ? <Check size={14} strokeWidth={4} /> : step.bad && !step.now ? <X size={14} strokeWidth={4} /> : <step.icon size={15} />}</li>
        ))}</ol>}
      </header>
      {children}
      {plan && <footer><PlanRow plan={plan} /></footer>}
    </section>
  );
}

/** 原因＋主按鈕＋旁邊的小按鈕。 */
export function PlanRow({ plan }) {
  const { why, main, extra = [], confirm } = plan;
  return (
    <>
      {why && <p className="why" role="alert"><AlertTriangle size={18} />{why}</p>}
      <div className="plan-row">{confirm}{main && <MainButton {...main} />}{extra.map((one) => <SideButton key={one.label} {...one} />)}</div>
    </>
  );
}
/** free：兩種都可以的開關，沒勾也不提醒。 */
export function Confirm({ check, on, onToggle, nudge, icon: Icon, free = false }) {
  return (
    <button type="button" key={nudge} className={`confirm ${free ? "free" : ""} ${on ? "ok" : ""} ${!on && nudge ? "nudge" : ""}`} aria-pressed={on} title={check.hint} onClick={onToggle}>
      <Icon size={20} /><strong>{check.name}</strong><i>{on && <Check size={14} strokeWidth={4} />}</i>
    </button>
  );
}
