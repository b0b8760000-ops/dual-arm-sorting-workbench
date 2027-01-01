import { AlertTriangle, ArrowDown, ArrowLeft, ArrowRight, ArrowUp, Check, ChevronsDown, ChevronsUp, CircleDot, House } from "lucide-react";
import { missingBefore, nextStep, stepMark } from "../flow/progress.js";
import { stageOf } from "../flow/stages.js";
import { STEPS } from "../flow/steps.js";
import { Card, CheckCard } from "./Card.jsx";
import { ArmIcon, STAGE_ICONS } from "./icons.jsx";
import { ARM_NAMES, DIR_WORDS, HOLD, PART_NAMES, PEOPLE, reason } from "./words.js";

/** 圖示照 3D 的樣子：下游往右、左臂在上。 */
const DIR_ICONS = { "+X": ArrowRight, "-X": ArrowLeft, "+Y": ArrowUp, "-Y": ArrowDown, "+Z": ChevronsUp, "-Z": ChevronsDown };
const PART_ICONS = { X: ArrowRight, Y: ArrowUp, Z: ChevronsUp, suction: CircleDot, home: House };

const TAP = { X: "點一下走", Y: "點一下走", Z: "點一下走", suction: "點一下吸", home: "點一下回" };

/** 第 2 關：左邊選手臂，右邊五項，點哪一項就做哪一項。 */
export function CheckCards({ check }) {
  const { phase, part, arm } = check;
  if (phase === "pick") {
    return (
      <div className="cards" role="group" aria-label="實際往哪邊走">
        {check.options.map((key) => <Card key={key} icon={DIR_ICONS[key]} name={DIR_WORDS.world[key]} state="往這邊" tone="idle ask-dir" onClick={() => check.actions.look(key)} />)}
      </div>
    );
  }
  const state = (name) => ({ look: `走了 ${check.went?.toFixed(1)} mm`, held: "吸住了嗎", release: "點一下放開", empty: "放開了嗎" }[phase] || (check.busy ? "正在做" : TAP[name]));
  return (
    <>
      {check.note && <p className="warn" role="alert"><AlertTriangle size={18} />{reason(check.note, ARM_NAMES[arm])}</p>}
      <div className="cards">
        <div className="arm-pick tall" role="group" aria-label="選手臂">
          {["left", "right"].map((id) => {
            const marks = check.marks(id), count = marks.filter((one) => one.done).length;
            return <button type="button" key={id} className={`arm-${id}`} aria-pressed={arm === id} disabled={check.busy} onClick={() => check.setArm(id)}><ArmIcon size={22} />{ARM_NAMES[id]}<small>{count === marks.length ? <Check size={14} strokeWidth={4} /> : `${count}/${marks.length}`}</small></button>;
          })}
        </div>
        {check.marks(arm).map(({ part: name, done }) => {
          const now = name === part;
          return <Card key={name} icon={PART_ICONS[name]} name={PART_NAMES[name]} state={now ? state(name) : done ? "對了" : "還沒"} tone={now ? "busy" : done ? "ok" : "idle"} tick={done && !now} spin={now && check.busy}
            onClick={() => check.tap(name)} off={!check.canTap(name)} label={`${ARM_NAMES[arm]}${PART_NAMES[name]}，${done ? "做過了，點一下再做一次" : TAP[name]}`} />;
        })}
        {(part === "suction" ? !check.air || phase === "idle" : phase === "idle") && part && (part === "suction"
          ? <CheckCard check={HOLD} on={check.air} onToggle={check.toggleAir} nudge={check.nudge} />
          : <CheckCard check={PEOPLE} on={check.people} onToggle={check.togglePeople} nudge={check.nudge} />)}
      </div>
    </>
  );
}

/** 第 3～8 關的步驟骨架。done 存好了、trial 試做過（前面的關還沒過，不算數）。 */
export function StepCards({ progress, id, busy, children }) {
  const next = nextStep(progress, id);
  return (
    <div className="cards">
      {STEPS[id].map((step) => {
        const mark = stepMark(progress, id, step.id), now = next?.id === step.id;
        return <Card key={step.id} icon={mark ? Check : STAGE_ICONS[id]} name={step.name} state={mark === "done" ? "已存" : mark === "trial" ? "試做過" : now ? (busy ? "正在做" : "這一步") : "還沒"}
          tone={mark === "done" ? "ok" : mark === "trial" ? "trial" : now ? "busy" : "idle"} spin={now && busy} />;
      })}
      {children}
    </div>
  );
}

/** 動態要前面全部通過；缺哪幾關，點了就過去。 */
export function MissingCards({ progress, onGo }) {
  return (
    <div className="cards" role="alert">
      {missingBefore(progress, "dynamic").map((id) => <Card key={id} icon={STAGE_ICONS[id]} name={stageOf(id).name} state={progress.stages[id].status === "recheck" ? "要重驗" : "還沒過"} tone={progress.stages[id].status === "recheck" ? "trial" : "idle"} onClick={() => onGo(id)} />)}
    </div>
  );
}
