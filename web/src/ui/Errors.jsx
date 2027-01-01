import { Camera, Check, X } from "lucide-react";
import { errorsOf } from "../flow/progress.js";
import { ArmIcon } from "./icons.jsx";
import { DEVICE_NAMES } from "./words.js";

const TONE_WORDS = { none: "還沒量", skip: "略過，沒核對", ok: "合格", bad: "沒過", old: "上次合格，要重驗" };
/** 量出來的誤差，第 3～8 關一直看得到。自己一列，不蓋住任何東西。 */
export function Errors({ progress }) {
  return (
    <dl className="errors" aria-label="量出來的誤差，單位 mm">
      <dt className="errors-name">誤差</dt>
      {errorsOf(progress).map(({ id, error, limit, tone }) => (
        <div key={id} className={tone} title={`${DEVICE_NAMES[id]}：${TONE_WORDS[tone]}（${limit} mm 以內才過）`}>
          <dt>{id.startsWith("camera") ? <Camera size={16} /> : <ArmIcon size={16} />}{DEVICE_NAMES[id]}</dt>
          <dd aria-label={error === null ? TONE_WORDS[tone] : `${error.toFixed(1)} mm，${TONE_WORDS[tone]}`}>{tone === "skip" ? <span>略過</span> : <><b>{error === null ? "－" : error.toFixed(1)}</b><small>mm</small></>}{tone === "ok" ? <Check size={15} strokeWidth={4} /> : tone === "bad" ? <X size={15} strokeWidth={4} /> : tone === "old" ? <i>!</i> : null}</dd>
        </div>
      ))}
    </dl>
  );
}

/** 剛量完：大字的誤差。 */
export function BigError({ name, error, limit }) {
  const pass = error <= limit;
  return <p className={`big-error ${pass ? "ok" : "bad"}`}><small>{name}</small><b>{error.toFixed(1)}<i>mm</i></b><small>{pass ? <Check size={14} strokeWidth={4} /> : <X size={14} strokeWidth={4} />}{limit} mm 內合格</small></p>;
}
