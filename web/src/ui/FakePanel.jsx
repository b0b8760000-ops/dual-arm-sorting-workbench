import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { CheckCheck, FlaskConical, Power, RotateCcw, SkipForward } from "lucide-react";

const FAULTS = [
  ["鏡頭沒畫面", [["camera.main", "主"], ["camera.left", "左"], ["camera.right", "右"]]],
  ["手臂連不上", [["link.left", "左"], ["link.right", "右"]]],
  ["回原點失敗", [["home.left", "左"], ["home.right", "右"]]],
  ["移動失敗", [["move.left", "左"], ["move.right", "右"]]],
];

const CAMS = [["main", "主"], ["left", "左"], ["right", "右"]], ARMS = [["left", "左"], ["right", "右"]];
const each = (key, list) => list.map(([id, label]) => [`${key}.${id}`, label]);
/** 第 3～8 關最可能發生的失敗，只列現在這一關的。 */
const STAGE_FAULTS = {
  camera: [["看不到十字", each("photo", CAMS)], ["十字紙歪了", each("paper", CAMS)], ["鏡頭被碰過（沿用時）", each("bump", CAMS)]],
  arm: [["十字紙歪了", each("cross", ARMS)], ["核對差太多", each("check", ARMS)], ["紙下墊到東西", each("height", ARMS)]],
  static: [["鏡頭找不到", [["find", "開"]]], ["沒吸到", [["miss", "開"]]], ["掉在半路", [["drop", "開"]]]],
  vision: [["模型打不開", [["model", "開"]]], ["沒看清楚", [["blur", "開"]]], ["判錯", [["wrong", "開"]]]],
  timing: [["一趟量歪", [["time.left", "左"], ["time.right", "右"]]], ["鏡頭測速不準", [["sense.jitter", "跳動"], ["sense.bias", "偏快"]]], ["沒看到橡皮擦", [["belt.none", "開"]]]],
};
const LINE = [["鏡頭測速不準", [["sense.jitter", "跳動"], ["sense.bias", "偏快"]]], ["來不及", [["line.late", "開"]]], ["沒看清楚", [["line.blur", "開"]]], ["沒吸到", [["line.slip", "開"]]], ["手臂停住", [["line.arm.left", "左"], ["line.arm.right", "右"]]]];
STAGE_FAULTS.dynamic = STAGE_FAULTS.show = LINE;

/** 只有假資料、模擬設備時才出現：切換失敗情況、跳進度、少動畫。 */
export function FakePanel({ test, fake, running, stage, onProgress, stagePassable, armsUp, calm, systemCalm, onCalm }) {
  const [open, setOpen] = useState(false);
  const [cut, setCut] = useState(test.isBroken);
  const box = useRef(null);
  // 運轉中就塞給還來得及的下一件，不用等下次啟動
  const toggle = (key) => { if (running && key.startsWith("line.") && test.inject(key)) setOpen(false); else test.toggleFault(key); };
  const faults = useSyncExternalStore(test.subscribeFaults, test.getFaults);
  useEffect(() => {
    if (!open) return undefined;
    const outside = (event) => { if (!box.current?.contains(event.target)) setOpen(false); };
    const escape = (event) => { if (event.key === "Escape") setOpen(false); };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("pointerdown", outside); document.removeEventListener("keydown", escape); };
  }, [open]);
  return (
    <div className="fake" ref={box}>
      <button type="button" className="fake-chip" aria-expanded={open} onClick={() => { setOpen(!open); setCut(test.isBroken()); }}>
        <FlaskConical size={18} />{fake ? "假資料" : "模擬設備"}{faults.length > 0 && <b>{faults.length}</b>}
      </button>
      {open && (
        <div className="fake-panel">
          <h2>下一次會失敗</h2>
          {[...(STAGE_FAULTS[stage] || []), ...FAULTS].map(([name, options]) => (
            <div className="fake-row" key={name}>
              <span>{name}</span>
              {options.map(([key, label]) => (
                <button type="button" key={key} aria-label={`${name}：${label}`} aria-pressed={faults.includes(key)} onClick={() => toggle(key)}>{label}</button>
              ))}
            </div>
          ))}
          <h2>現在發生</h2>
          {["dynamic", "show"].includes(stage) && <button type="button" className="switch" role="switch" aria-checked={cut} onClick={() => { test.setBroken(!cut); setCut(!cut); }}><span>資料中斷</span><i /></button>}
          <div className="fake-row"><span>手臂斷線</span>{[["left", "左"], ["right", "右"]].map(([id, label]) => <button type="button" key={id} aria-label={`手臂斷線：${label}`} disabled={!armsUp[id]} onClick={() => { test.drop(id); setOpen(false); }}>{label}</button>)}</div>
          <div className="fake-row"><span>擺到範圍邊緣</span>{[["left", "左"], ["right", "右"]].map(([id, label]) => <button type="button" key={id} aria-label={`擺到範圍邊緣：${label}`} disabled={!armsUp[id]} onClick={() => { test.toEdge(id); setOpen(false); }}>{label}</button>)}</div>
          {fake && <><div className="fake-grid one"><button type="button" onClick={() => { onProgress("restart"); setOpen(false); }}><Power size={18} />中途重開</button></div>
          <h2>進度</h2>
          <div className="fake-grid">
            <button type="button" onClick={() => onProgress("reset")}><RotateCcw size={18} />從頭</button>
            <button type="button" disabled={!stagePassable} onClick={() => onProgress("pass")}><SkipForward size={18} />這關過</button>
            <button type="button" onClick={() => onProgress("all")}><CheckCheck size={18} />全部過</button>
          </div>
          </>}
          <h2>畫面</h2>
          <button type="button" className="switch" role="switch" aria-checked={calm} disabled={systemCalm} onClick={() => onCalm(!calm)}>
            <span>少動畫{systemCalm ? "（系統已開）" : ""}</span><i />
          </button>
        </div>
      )}
    </div>
  );
}
