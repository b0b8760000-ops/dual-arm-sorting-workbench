import { useEffect, useRef, useState } from "react";
import { AlertTriangle, ArrowDown, Check, ChevronDown, FolderInput, History, Layers, MonitorPlay, Plus, ShieldCheck, TriangleAlert, X, Zap } from "lucide-react";
import { activeGroup, GROUP_STAGES, LOAD_UP_TO, loadable, loadUpTo, untouched } from "../flow/progress.js";
import { MainButton, SideButton } from "./Card.jsx";
import { reason } from "./words.js";
import { stageOf } from "../flow/stages.js";
import { STAGE_ICONS } from "./icons.jsx";

/** 載入測過的：選一組，再選載入到第幾關。已通過的不動。可以核對再用，或人確認都沒動過就直接用，最遠到展示頁。 */
function LoadFrom({ progress, sources, want, locked, onLoad, onClose }) {
  const [pick, setPick] = useState(null), [to, setTo] = useState(null), [asking, setAsking] = useState(false);
  const chosen = sources.find((one) => one.id === pick) || sources.find((one) => one.ids.includes(want)) || sources[0]; // 「原本」排第一個
  const reach = LOAD_UP_TO.filter((id) => loadUpTo(progress, chosen.id, id)), end = reach.includes(to) ? to : reach.at(-1), ids = (end && loadUpTo(progress, chosen.id, end)) || [];
  const lost = ids.filter((id) => !untouched(progress, id) && (Object.keys(progress.stages[id].steps).length > 0 || (progress.stages[id].last && !progress.stages[id].last.loaded))); // 人自己量過、會被換掉的
  const show = end === "dynamic", stop = show ? "展示頁" : end ? stageOf(end).name : "";
  return (
    <>
      <h2>載入哪一組</h2>
      {sources.map((one) => (
        <button type="button" key={one.id} className="group" aria-pressed={one.id === chosen.id} onClick={() => { setPick(one.id); setTo(null); }}>
          <span className="group-name"><strong>{one.name}</strong><em>{one.ids.length} 關</em></span>
        </button>
      ))}
      <h2>載入到第幾關</h2>
      <div className="load-stages" role="group" aria-label="載入到第幾關">{LOAD_UP_TO.map((id) => {
        const last = id === "dynamic", Icon = last ? MonitorPlay : STAGE_ICONS[id], passed = progress.stages[id].status === "passed", name = last ? "展示頁" : stageOf(id).name, on = Boolean(end) && LOAD_UP_TO.indexOf(id) <= LOAD_UP_TO.indexOf(end);
        return <button type="button" key={id} aria-pressed={on} aria-label={`載入到${name}`} disabled={!reach.includes(id)} className={`${passed ? "passed" : ""} ${id === end ? "end" : ""}`} title={passed ? `${name}已經通過，不動` : undefined} onClick={() => setTo(id)}>
          <i><Icon size={17} />{(on || passed) && <b>{passed ? <Check size={10} strokeWidth={4} /> : <ArrowDown size={10} strokeWidth={4} />}</b>}</i>{name}</button>;
      })}</div>
      <p className="tip">{locked ? "手臂停下才能載入" : lost.length ? `你量的會換掉：${lost.map((id) => stageOf(id).name).join("、")}` : "點圖示，選到哪裡"}</p>
      {!locked && <button type="button" className="soft dark" disabled={!ids.length} onClick={() => setAsking(true)}><Zap size={18} />不核對，直接用到{stop}</button>}
      <div className="group-pair"><button type="button" className="soft" onClick={onClose}>先不要</button>
        {!locked && <button type="button" className="soft" disabled={!ids.length} onClick={() => onLoad(chosen.id, ids, false)}><FolderInput size={18} />載入，再核對</button>}</div>
      {asking && <DirectAsk ids={ids} show={show} onYes={() => onLoad(chosen.id, ids, true)} onNo={() => setAsking(false)} />}
    </>
  );
}
/** 直接用之前問一次：程式不會知道東西有沒有被動過，只有人知道。放在面板裡面，按它才不會把面板收掉。 */
function DirectAsk({ ids, show, onYes, onNo }) {
  return (
    <div className="write-back" role="alertdialog" aria-modal="true" aria-label="不核對，直接用" onKeyDown={(event) => { if (event.key === "Escape") { event.stopPropagation(); onNo(); } }}>
      <section className="write-card skip-ask">
        <header><TriangleAlert size={24} /><strong>鏡頭、手臂、鐵邊都沒動過？</strong></header>
        <ul><li>不核對：<b>{ids.map((id) => stageOf(id).name).join("、")}</b></li><li>有動過就會<b>吸歪，甚至撞到皮帶</b></li>{show && <li>第一件先看著吸，手放在<b>實體急停</b></li>}</ul>
        <footer><MainButton label="都沒動過，直接用" icon={Zap} onClick={onYes} /><SideButton label="先不要" icon={X} onClick={onNo} /></footer>
      </section>
    </div>
  );
}

/** 校正分組：驗證過的不會被覆蓋，隨時切得回來。open：null 關著、"use" 換組、"load" 載入測過的。 */
export function Groups({ progress, locked, open, onOpen, onUse, onNew, onRestore, onLoad }) {
  const [pick, setPick] = useState(null), [note, setNote] = useState("");
  const setOpen = (on) => onOpen(on ? "use" : null);
  const box = useRef(null);
  useEffect(() => {
    if (!open) { setPick(null); setNote(""); return undefined; }
    const outside = (event) => { if (!box.current?.contains(event.target)) setOpen(false); };
    const escape = (event) => { if (event.key === "Escape") setOpen(false); };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("pointerdown", outside); document.removeEventListener("keydown", escape); };
  }, [open]);
  const now = activeGroup(progress), chosen = progress.groups.find((one) => one.id === (pick || progress.group));
  const other = chosen.id !== progress.group;
  const sources = progress.groups.map((one) => ({ id: one.id, name: one.name, ids: loadable(progress, one.id) })).filter((one) => one.ids.length);
  return (
    <div className="groups" ref={box}>
      <button type="button" className="group-chip" aria-expanded={Boolean(open)} aria-label={`校正：${now.name}`} onClick={() => setOpen(!open)}><Layers size={17} />{now.name}<ChevronDown size={16} /></button>
      {open === "load" && sources.length > 0 && <div className="group-panel"><LoadFrom progress={progress} sources={sources} want={progress.current} locked={locked} onLoad={onLoad} onClose={() => setOpen(false)} /></div>}
      {open === "use" && (
        <div className="group-panel">
          <h2>用哪一組校正</h2>
          {progress.groups.map((one) => {
            const stages = one.stages || progress.stages, count = GROUP_STAGES.filter((id) => ["passed", "skipped"].includes(stages[id].status)).length;
            return (
              <button type="button" key={one.id} className="group" aria-pressed={one.id === chosen.id} onClick={() => setPick(one.id)}>
                <span className="group-name"><strong>{one.name}</strong>{one.id === progress.group && <em className="on"><Check size={12} strokeWidth={4} />使用中</em>}
                  {one.verified ? <em className="safe"><ShieldCheck size={14} />{one.id === "original" ? "不會被改" : "通過了"}</em> : <em>{count}/{GROUP_STAGES.length}</em>}</span>
                <span className="group-dots">{GROUP_STAGES.map((id) => { const Icon = STAGE_ICONS[id]; return <i key={id} className={stages[id].status} title={stageOf(id).name}><Icon size={14} /></i>; })}</span>
              </button>
            );
          })}
          {locked ? <p className="tip">手臂停下才能換</p> : other
            ? <><p className="tip">換過去後，動態夾取要重驗</p><button type="button" className="soft dark" onClick={() => { onUse(chosen.id); setOpen(false); }}>切到「{chosen.name}」</button></>
            : <><div className={sources.length ? "group-pair" : "group-one"}><button type="button" className="soft" onClick={() => { onNew(); setOpen(false); }}><Plus size={18} />從頭做一組</button>
                {sources.length > 0 && <button type="button" className="soft" onClick={() => onOpen("load")}><FolderInput size={18} />載入測過的</button>}</div>
              {onRestore && progress.group !== "original" && <button type="button" className="soft" onClick={async () => { setNote(""); const no = await onRestore(); if (no) setNote(reason(no, "")); else if (no === null) setOpen(false); }}><History size={18} />還原設定</button>}
              {note && <p className="tip" role="alert"><AlertTriangle size={16} />{note}</p>}</>}
        </div>
      )}
    </div>
  );
}
