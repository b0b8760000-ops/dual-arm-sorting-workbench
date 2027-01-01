import { Eye, LoaderCircle, Video, VideoOff } from "lucide-react";
import { CAMERA_IDS } from "../data/contract.js";
import { look } from "../data/look.js";
import { frameOf } from "../scene/lens.js";
import { LiveImage } from "./LiveImage.jsx";
import { DEVICE_NAMES } from "./words.js";

/** 三台鏡頭的小畫面，點一下放大。真鏡頭一次只開一台：沒開著的停在最後一張，變暗，點了才換成看它。現在是假影像：從 3D 裡同一個位置看過去。 */
export function Pips({ states, screens, onOpen, live, turns, awake }) {
  return (
    <div className="pips">
      {CAMERA_IDS.map((id) => {
        const state = states[id];
        const rest = state === "ok" && live && awake?.[id] === false;
        const name = DEVICE_NAMES[`camera.${id}`];
        return (
          <figure className={`pip ${state} ${rest ? "rest" : ""} ${frameOf(id, turns)[0] < 1000 ? "tall" : ""}`} key={id} role="button" tabIndex={0} onClick={() => onOpen(id)}
            onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onOpen(id); } }} aria-label={`${name}：${{ ok: rest ? "停著" : look.picture || "有畫面", busy: "掃描中", fail: "沒有畫面", idle: "未開" }[state]}，點一下放大`}>
            <div className="pip-screen" ref={(node) => { screens.current[id] = state === "ok" ? node : null; }}>
              {state === "ok" && live && <LiveImage camera={id} every={rest ? 3000 : 90} wide={400} />}
              {rest && <Eye className="pip-eye" size={24} />}
              {state === "busy" && <LoaderCircle className="spin" size={24} />}
              {state === "fail" && <VideoOff size={26} />}
              {state === "idle" && <Video size={24} />}
            </div>
            <figcaption><span>{name}</span>{state === "ok" && look.picture && <em>{look.picture}</em>}</figcaption>
          </figure>
        );
      })}
    </div>
  );
}
