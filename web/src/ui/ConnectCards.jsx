import { AlertTriangle, ArrowRight, Camera, VideoOff } from "lucide-react";
import { CAMERA_IDS } from "../data/contract.js";
import { Card, CheckCard } from "./Card.jsx";
import { ArmIcon, FIX_ICONS } from "./icons.jsx";
import { CHECKS, DEVICE_NAMES, FAILS } from "./words.js";

export const CAMERA_STATE = { idle: ["未掃描", "idle"], busy: ["掃描中", "busy"], ok: ["有畫面", "ok"], fail: ["沒有畫面", "fail"] };
export function armState({ link, home }) {
  if (link === "off") return ["未連線", "idle"];
  if (link === "busy") return ["連線中", "busy"];
  if (link === "lost") return ["斷線", "fail"];
  if (link === "fail") return ["連不上", "fail"];
  return { no: ["已連線", "ok"], busy: ["回原點中", "busy"], yes: ["在原點", "ok"], fail: ["停在半路", "fail"] }[home];
}

/** 失敗：哪一個 → 做什麼。只有這時才用紅色。 */
function FailRow({ failures, connect }) {
  const plan = FAILS[failures[0].code];
  return (
    <div className="cards fail-row" role="alert">
      {failures.map(({ device }) => (
        <div className="card fail" key={device}>
          <span className="card-icon">{device.startsWith("camera") ? <VideoOff size={26} /> : <ArmIcon size={26} />}<b className="card-tick"><AlertTriangle size={12} strokeWidth={3} /></b></span>
          <strong>{DEVICE_NAMES[device]}</strong>
          <small>{plan.state}</small>
        </div>
      ))}
      {plan.fixes.map(([icon, text], index) => {
        const Icon = FIX_ICONS[icon];
        return (
          <div className="fix" key={text}>
            <ArrowRight className="fix-arrow" size={20} />
            <div className="card fix-card"><span className="card-icon"><Icon size={26} /><b className="card-tick step">{index + 1}</b></span><strong>{text}</strong></div>
          </div>
        );
      })}
      {connect.askClear && (
        <div className="fix">
          <ArrowRight className="fix-arrow" size={20} />
          <CheckCard check={CHECKS[2]} on={connect.checks.people} onToggle={connect.toggle} nudge={connect.nudge} />
        </div>
      )}
    </div>
  );
}

export function ConnectCards({ connect, devices }) {
  const { step, failures, busy } = connect;
  if (connect.watching || step === "done") return null;
  if (step === "checks") {
    return (
      <div className="cards">
        {CHECKS.map((check) => <CheckCard key={check.id} check={check} on={connect.checks[check.id]} onToggle={connect.toggle} nudge={connect.nudge} />)}
      </div>
    );
  }
  if (failures.length && !busy) return <FailRow failures={failures} connect={connect} />;
  if (step === "cameras") {
    return (
      <div className="cards">
        {CAMERA_IDS.map((id) => {
          const [state, tone] = CAMERA_STATE[devices.cameras[id].state];
          const tap = tone === "idle" && !busy; // 三台一起掃描，點哪一台都一樣
          return <Card key={id} icon={Camera} name={DEVICE_NAMES[`camera.${id}`]} state={tap ? "點一下掃描" : state} tone={tone} spin={tone === "busy"} onClick={connect.run} off={!tap} />;
        })}
      </div>
    );
  }
  return (
    <div className="cards">
      {connect.askClear && <CheckCard check={CHECKS[2]} on={connect.checks.people} onToggle={connect.toggle} nudge={connect.nudge} />}
      {["left", "right"].map((id) => {
        const [state, tone] = armState(devices.arms[id]);
        const tap = connect.armTap(id), waits = step === "home" && !busy && !tap && devices.arms[id].home === "no";
        return <Card key={id} icon={ArmIcon} name={DEVICE_NAMES[`arm.${id}`]} state={tap ? (step === "arms" ? "點一下連線" : "點一下回原點") : waits ? "等右臂先回" : state} tone={`${tone} arm-${id}`} spin={tone === "busy"} onClick={() => tap?.()} off={!tap} />;
      })}
    </div>
  );
}
