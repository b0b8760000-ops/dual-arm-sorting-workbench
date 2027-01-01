import { useEffect, useState } from "react";
import { Cable, Camera, Check, LoaderCircle, X } from "lucide-react";
import { ARM_IDS, CAMERA_IDS } from "../data/contract.js";
import { look } from "../data/look.js";
import { MainButton, SideButton } from "./Card.jsx";
import { ARM_NAMES, reason } from "./words.js";

const SPOT = { main: "主", left: "左", right: "右" };
const ARMS = [...ARM_IDS].reverse(); // 左、右，和畫面上一樣
/** 把 role 換成 pick；原本占著 pick 的那個位置，換成 role 原來的。 */
const swapped = (map, role, pick) => { const other = Object.keys(map).find((one) => map[one] === pick); return { ...map, ...(other ? { [other]: map[role] } : {}), [role]: pick }; };
const whole = (map, found) => { const picked = Object.values(map); return new Set(picked).size === picked.length && picked.every((one) => found.includes(one)); };

/** 認設備：這台電腦找到的鏡頭和序列埠，各是哪個位置、哪支手臂。打開時會先全部斷線。 */
export function DeviceCard({ source, onDone, onClose }) {
  const [found, setFound] = useState(null), [pick, setPick] = useState(null), [busy, setBusy] = useState(false), [why, setWhy] = useState(""), [stamp] = useState(() => Date.now());
  useEffect(() => {
    let live = true;
    source.listDevices().then((got) => { if (!live) return; if (got.ok) { setFound(got); setPick(got.now); } else setWhy(reason(got.failures?.[0]) || "現在不能找"); }).catch(() => live && setWhy("沒有回應"));
    return () => { live = false; };
  }, []);
  const cameraOk = found && whole(pick.cameras, found.cameras.map((one) => one.id)), portOk = found && whole(pick.ports, found.ports.map((one) => one.name));
  const save = async () => {
    if (busy || (!cameraOk && !portOk)) return;
    setBusy(true); setWhy("");
    try {
      const got = await source.setDevices({ cameras: cameraOk ? pick.cameras : null, ports: portOk ? pick.ports : null });
      if (got.ok) onDone(got.changed, cameraOk && portOk ? null : cameraOk ? "手臂沒改，之後再認" : "鏡頭沒改，之後再認"); else setWhy(reason(got.failures?.[0]) || "沒有存成，再按一次");
    } catch (error) { console.error(error); setWhy("沒有回應，再按一次"); } finally { setBusy(false); }
  };
  const short = found && [!cameraOk && (found.cameras.length < CAMERA_IDS.length ? `鏡頭只找到 ${found.cameras.length} 台` : "鏡頭還沒選好"), !portOk && (found.ports.length < ARM_IDS.length ? `手臂只找到 ${found.ports.length} 支` : "手臂還沒選好")].filter(Boolean).join("、");
  return (
    <div className="write-back" role="dialog" aria-modal="true" aria-label="認設備" onKeyDown={(event) => { if (event.key === "Escape") onClose(); }}>
      <section className="write-card wire">
        <header><Cable size={24} /><strong>認設備</strong></header>
        {found ? (
          <>
            <div className="wire-cameras">{found.cameras.map((one) => (
              <figure key={one.id}>
                {one.picture && look.found ? <img src={look.found(one.id, stamp)} alt={one.name} /> : <i><Camera size={30} /></i>}
                <figcaption title={one.name}>{one.name}</figcaption>
                <div className="seg" role="group" aria-label={`${one.name}是哪一台`}>{CAMERA_IDS.map((role) => <button type="button" key={role} aria-pressed={pick.cameras[role] === one.id} onClick={() => setPick((old) => ({ ...old, cameras: swapped(old.cameras, role, one.id) }))}>{SPOT[role]}</button>)}</div>
              </figure>
            ))}</div>
            <div className="wire-arms">{ARMS.map((arm) => (
              <div key={arm} className={`arm-${arm}`}><strong>{ARM_NAMES[arm]}</strong>
                <div className="seg" role="group" aria-label={`${ARM_NAMES[arm]}接哪個序列埠`}>{found.ports.map((one) => <button type="button" key={one.name} title={one.word} aria-pressed={pick.ports[arm] === one.name} onClick={() => setPick((old) => ({ ...old, ports: swapped(old.ports, arm, one.name) }))}>{one.name}</button>)}</div>
              </div>
            ))}</div>
          </>
        ) : <p className="tip">{why || <><LoaderCircle className="spin" size={18} />正在找</>}</p>}
        <p className={found && (why || short) ? "tip bad" : "tip"}>{(found && (why || short)) || "已經先斷線。設好後，從第 1 關再連一次"}</p>
        <footer><MainButton label={cameraOk === portOk ? "套用" : cameraOk ? "只套用鏡頭" : "只套用手臂"} icon={Check} busy={busy} wait={!cameraOk && !portOk} onClick={save} /><SideButton label="先不要" icon={X} onClick={onClose} /></footer>
      </section>
    </div>
  );
}
