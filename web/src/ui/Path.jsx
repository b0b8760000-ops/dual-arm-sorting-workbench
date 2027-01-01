import { Check, Lock, MonitorPlay, SkipForward } from "lucide-react";
import { iconState, showUnlocked } from "../flow/progress.js";
import { SHOW_ID, STAGES } from "../flow/stages.js";
import { STAGE_ICONS } from "./icons.jsx";

const STATE_WORDS = { ok: "通過", recheck: "要重驗", skipped: "已略過", idle: "未到" };

/** 上方八個圓圖示。綠＝通過、藍＝現在、灰＝未到、黃＝要重驗、虛線＝略過。 */
export function Path({ progress, onGo }) {
  const unlocked = showUnlocked(progress);
  return (
    <nav className="path" aria-label="八關">
      {STAGES.map(({ id, name }, index) => {
        const Icon = STAGE_ICONS[id];
        const state = iconState(progress, id);
        const now = progress.current === id, loose = state === "ok" && progress.stages[id].trusted;
        return (
          <span className="path-step" key={id}>
            {index > 0 && <i className={`path-line ${iconState(progress, STAGES[index - 1].id)}`} />}
            <button type="button" className={`path-dot ${state} ${loose ? "loose" : ""}`} data-name={name} aria-current={now ? "step" : undefined}
              aria-label={`${index + 1} ${name}，${now ? "現在，" : ""}${loose ? "沒核對過" : STATE_WORDS[state]}`} title={loose ? "沒核對過" : undefined} onClick={() => onGo(id)}>
              <Icon size={21} />
              {state === "ok" && <b className="path-badge ok"><Check size={11} strokeWidth={4} /></b>}
              {state === "recheck" && <b className="path-badge recheck">!</b>}
              {state === "skipped" && <b className="path-badge skipped"><SkipForward size={10} strokeWidth={3.4} /></b>}
            </button>
          </span>
        );
      })}
      <span className="path-step">
        <i className={`path-line ${unlocked ? "ok" : "idle"}`} />
        <button type="button" className={`path-dot show ${unlocked ? "ok" : "idle"}`} data-name="展示網" aria-current={progress.current === SHOW_ID ? "step" : undefined}
          aria-label={`展示網，${unlocked ? "已解鎖" : "未解鎖，只能看示範"}`} onClick={() => onGo(SHOW_ID)}>
          <MonitorPlay size={21} />
          {!unlocked && <b className="path-badge lock"><Lock size={10} strokeWidth={3} /></b>}
        </button>
      </span>
    </nav>
  );
}
