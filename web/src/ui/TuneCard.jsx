import { useEffect, useState } from "react";
import { Check, SlidersHorizontal, X } from "lucide-react";
import { ARM_IDS } from "../data/contract.js";
import { lanesOfArm } from "../flow/targets.js";
import { MainButton, SideButton } from "./Card.jsx";
import { NumberField } from "./NumberField.jsx";
import { ARM_NAMES, LANE_NAMES, reason } from "./words.js";

const ROWS = [["travel", "搬運速度", "mm/秒"], ["down", "下降速度", "mm/秒"], ["hover", "等待高度", "mm"], ["safe", "搬運高度", "mm"], ["radius", "最小半徑", "mm"]];
const ARMS = [...ARM_IDS].reverse(); // 左、右，和畫面上一樣
const outside = (value, [low, high]) => !Number.isFinite(value) || value < low || value > high;

/** 運轉設定：帶速、手臂速度、高度、同時到先吸哪一道。輸送帶是定速，這裡填的就是運轉時用的那個速度。 */
export function TuneCard({ source, belt, onDone, onClose, onFork }) {
  const [limits, setLimits] = useState(null), [draft, setDraft] = useState(null), [busy, setBusy] = useState(false), [why, setWhy] = useState("");
  useEffect(() => {
    let live = true;
    source.getTune().then((got) => { if (live && got.ok) { setLimits({ ...got.limits, belt: got.belt }); setDraft({ belt, arms: got.tune.arms, first: got.tune.first }); } else if (live) setWhy("讀不到設定"); }).catch(() => live && setWhy("讀不到設定"));
    return () => { live = false; };
  }, []);
  const bad = draft && limits && (outside(draft.belt, limits.belt) || ARMS.some((arm) => ROWS.some(([key]) => outside(draft.arms[arm][key], limits[key]))));
  const set = (arm, key, value) => setDraft((old) => ({ ...old, arms: { ...old.arms, [arm]: { ...old.arms[arm], [key]: value } } }));
  const save = async () => {
    if (busy || bad) return;
    setBusy(true); setWhy("");
    try {
      await onFork(); // 驗證過的那一組不改：先另開一組
      const moved = Math.abs(draft.belt - belt) > 0.005;
      const typed = moved ? await source.typeBelt({ speed: draft.belt }) : { ok: true };
      const got = typed.ok ? await source.setTune({ arms: draft.arms, first: draft.first }) : typed;
      if (!got.ok) { setWhy(reason(got.failures?.[0]) || "沒有存成，再按一次"); return; }
      onDone(moved ? typed.speed : null);
    } catch (error) { console.error(error); setWhy("沒有回應，再按一次"); } finally { setBusy(false); }
  };
  return (
    <div className="write-back" role="dialog" aria-modal="true" aria-label="運轉設定" onKeyDown={(event) => { if (event.key === "Escape") onClose(); }}>
      <section className="write-card tune">
        <header><SlidersHorizontal size={24} /><strong>運轉設定</strong></header>
        {draft && limits ? (
          <div className="write-rows"><table>
            <thead><tr><th scope="col" /><th scope="col" className="arm-left">左臂</th><th scope="col" className="arm-right">右臂</th><th scope="col">可填</th></tr></thead>
            <tbody>
              <tr><th scope="row">帶速</th><td colSpan={2} className={outside(draft.belt, limits.belt) ? "bad" : ""}><NumberField label="帶速" unit="mm/秒" value={draft.belt} step={0.1} onChange={(value) => setDraft((old) => ({ ...old, belt: value }))} /></td><td>{limits.belt.join("～")}</td></tr>
              {ROWS.map(([key, name, unit]) => (
                <tr key={key}><th scope="row">{name}</th>
                  {ARMS.map((arm) => <td key={arm} className={outside(draft.arms[arm][key], limits[key]) ? "bad" : ""}><NumberField label={`${ARM_NAMES[arm]}${name}`} unit={unit} value={draft.arms[arm][key]} onChange={(value) => set(arm, key, value)} /></td>)}
                  <td>{limits[key].join("～")}</td></tr>
              ))}
              <tr><th scope="row">同時到先吸</th>
                {ARMS.map((arm) => <td key={arm}><div className="seg" role="group" aria-label={`${ARM_NAMES[arm]}同時到先吸哪一道`}>{lanesOfArm(arm).map((lane) => <button type="button" key={lane} aria-pressed={draft.first[arm] === lane} onClick={() => setDraft((old) => ({ ...old, first: { ...old.first, [arm]: lane } }))}>{LANE_NAMES[lane]}</button>)}</div></td>)}
                <td /></tr>
            </tbody></table></div>
        ) : <p className="tip">{why || "讀取中"}</p>}
        <p className={why && draft ? "tip bad" : "tip"}>{(draft && why) || "輸送帶是定速：帶速填現在轉的速度。先吸的那道，也是手臂等待的位置。改了速度，提前量可能也要調"}</p>
        <footer><MainButton label="套用" icon={Check} busy={busy} wait={!draft || bad} onClick={save} /><SideButton label="先不要" icon={X} onClick={onClose} /></footer>
      </section>
    </div>
  );
}
