import { useEffect, useRef, useState } from "react";
import { Eye, FolderInput, Gauge, LoaderCircle, Hand, Lock, Magnet, Minus, Plus, Rows2, SlidersHorizontal } from "lucide-react";
import { ARM_IDS } from "../data/contract.js";
import { EXTRA_MAX, SIDE_MAX } from "../flow/progress.js";
import { ToolCard } from "./Tools.jsx";
import { NumberField } from "./NumberField.jsx";
import { ARM_NAMES, reason } from "./words.js";

/** 展示頁怎麼跑。mode、toBox、live 直接交給後端。 */
export const RUN_WAYS = Object.freeze({
  look: { name: "只看", icon: Eye, start: "開始看", tip: "只辨識，手臂不動", how: { mode: "check", toBox: false, live: false } },
  dry: { name: "空跑", icon: Hand, start: "開始空跑", tip: "手臂走完整路線，不開吸盤", how: { mode: "dry", toBox: true, live: false } },
  live: { name: "實吸", icon: Magnet, start: "開始運轉", tip: "開吸盤，瑕疵品放進盒子", how: { mode: "show", toBox: true, live: true } },
});
const CONF_ROWS = [["item", "物品"], ["eraser", "橡皮擦瑕疵"], ["tape", "立可帶瑕疵"]], ARMS = [...ARM_IDS].reverse(), TUNES = { // 兩臂各一個數字的微調
  lead: { name: "提前量", unit: "秒", step: 0.05, limits: [0.2, 6] },
  side: { name: "左右", unit: "mm", step: 0.5, limits: [-SIDE_MAX, SIDE_MAX] },
  extra: { name: "第 4 道", unit: "秒", step: 0.05, limits: [-EXTRA_MAX, EXTRA_MAX] }, // 只有右臂雙道才有
};
const inside = (kind, value) => Number.isFinite(value) && value >= TUNES[kind].limits[0] && value <= TUNES[kind].limits[1];

/** 停一下沒再動才送出去；收起卡片時還沒送的也送。前一次送完才送下一次，舊的不會後到。 */
function useLater(send, wait) {
  const now = useRef(send), held = useRef(null), timer = useRef(0), line = useRef(Promise.resolve());
  now.current = send;
  const flush = () => { clearTimeout(timer.current); const value = held.current; held.current = null; if (value !== null) line.current = line.current.then(() => now.current(value)).catch(console.error); };
  useEffect(() => flush, []);
  return (value) => { held.current = value; clearTimeout(timer.current); timer.current = setTimeout(flush, wait); };
}

/** 右側「調整」：模式、辨識模型、信心值、兩臂提前量與左右。改了就算，不用按套用；運轉中模型鎖住，模式等手臂做完手上這件就換，其他照改。 */
export function AdjustTool({ source, running, busy, way, onWay, belt, lead, side, extra, pair, onPair, leadLocked, model, onLead, onModel, onMore, onClose, box, canSwitch, switching, onSwitch }) {
  const [models, setModels] = useState(null), [conf, setConf] = useState(null), [limits, setLimits] = useState(null), [draft, setDraft] = useState({ lead, side, extra: { right: extra } }), [chosen, setKind] = useState("lead"), [loading, setLoading] = useState(false), [why, setWhy] = useState(""), [came, setCame] = useState("");
  const alive = useRef(true);
  const list = () => source.listModels().then((all) => { if (alive.current) setModels(all); }).catch(() => alive.current && setWhy("讀不到模型"));
  useEffect(() => {
    alive.current = true;
    list();
    source.getConf().then((got) => { if (alive.current && got.ok) { setConf(got.conf); setLimits(got.limits); } }).catch(console.error);
    return () => { alive.current = false; };
  }, []);
  const unsent = useRef(0); // 還沒存好的次數：這時存回來的是舊的，不能蓋掉正在按的
  useEffect(() => { if (!unsent.current) setDraft({ lead, side, extra: { right: extra } }); }, [lead.right, lead.left, side.right, side.left, extra]);
  const kind = chosen === "extra" && !pair ? "lead" : chosen;
  useEffect(() => { const timer = setTimeout(list, 800); return () => clearTimeout(timer); }, [model]); // 換了模型或換了組：重讀清單
  const tell = (got) => { if (alive.current) setWhy(got?.ok === false ? reason(got.failures?.[0]) || "沒有存成，再改一次" : ""); };
  const sendConf = useLater((next) => source.setConf({ conf: next }).then(tell).catch(() => tell({ ok: false })), 250);
  const sendLead = useLater((next) => { const upTo = unsent.current; return Promise.resolve(onLead(next)).then(tell).catch(() => tell({ ok: false })).finally(() => { if (unsent.current === upTo) unsent.current = 0; }); }, 500);
  const change = (arm, value) => { const next = { ...draft, [kind]: { ...draft[kind], [arm]: value } }; setDraft(next); if (Object.keys(TUNES).every((id) => Object.values(next[id]).every((one) => inside(id, one)))) { unsent.current += 1; sendLead({ ...next, extra: next.extra.right }); } };
  const tune = TUNES[kind], nudge = (arm, way) => change(arm, Math.min(tune.limits[1], Math.max(tune.limits[0], Math.round(((draft[kind][arm] ?? (kind === "lead" ? 1 : 0)) + way * tune.step) * 100) / 100)));
  const pick = async (id) => {
    setLoading(true); setWhy(""); setCame("");
    try { const got = await onModel(id); tell(got); await list(); } catch { tell({ ok: false }); } finally { if (alive.current) setLoading(false); }
  };
  // ---- 模式：運轉中換，手臂做完手上這件才會真的換過去 ----
  const [ask, setAsk] = useState(null), [target, setTarget] = useState(null); // ask：從只看換成會動的，要先確認人員；target：正要換過去的
  const shown = target || { way, pair }, still = running && (!canSwitch || switching || target !== null);
  useEffect(() => { if (!target) return undefined; const timer = setTimeout(() => setTarget(null), switching ? 60000 : 4000); return () => { clearTimeout(timer); if (switching) setTarget(null); }; }, [target, switching]);
  useEffect(() => { if (target && target.way === way && (way === "look" || target.pair === pair)) setTarget(null); }, [target, way, pair]);
  useEffect(() => { if (!running) { setAsk(null); setTarget(null); } }, [running]);
  const turn = async (next) => {
    if (next.way === way && next.pair === pair) { setAsk(null); return; }
    if (!running) { onWay(next.way); onPair(next.pair); return; }
    if (way === "look" && !next.sure) { setAsk(next); return; }
    setAsk(null); setTarget(next); setWhy("");
    try { const got = await onSwitch(next); tell(got); if (got?.ok === false && alive.current) setTarget(null); } catch { tell({ ok: false }); if (alive.current) setTarget(null); }
  };
  const file = useRef(null);
  /** 選檔案 → 後端檢查 → 通過就直接換成它。 */
  const bring = async (picked) => {
    if (!picked) return;
    setLoading(true); setWhy(""); setCame("");
    try {
      const got = await source.importModel(picked);
      if (!got.ok) { tell(got); return; }
      await list();
      const used = await onModel(got.id);
      tell(used); await list();
      if (alive.current && used?.ok !== false) setCame(got.had ? "這個模型本來就有，已換上" : "匯入好了，已換上");
    } catch { if (alive.current) setWhy("沒有匯入成功，再試一次"); } finally { if (alive.current) setLoading(false); }
  };
  const now = (model ? models?.find((one) => one.id === model) : models?.find((one) => one.now))?.id || ""; // 這一組選過就看它；後端的標記要等進度存好才會跟上
  return (
    <ToolCard id="adjust" icon={SlidersHorizontal} name="調整" onClose={onClose} box={box}>
      <div className="tool-body adjust-body">
        <div className="mode-head"><h2>模式</h2><button type="button" className="pair-flip" aria-pressed={shown.pair && shown.way !== "look"} disabled={still || shown.way === "look"} onClick={() => turn({ way, pair: !pair })}><Rows2 size={16} />右臂雙道</button></div>
        <div className="seg full" role="group" aria-label="模式">{Object.entries(RUN_WAYS).map(([id, one]) => <button type="button" key={id} aria-pressed={(ask?.way || shown.way) === id} disabled={still} onClick={() => turn({ way: id, pair })}><one.icon size={16} />{one.name}</button>)}</div>
        {ask ? <button type="button" className="soft dark sure" onClick={() => turn({ ...ask, sure: true })}><Hand size={16} />人員已離開，手臂開始動</button>
          : <p className="tip">{running && (switching || target) ? "手臂做完手上這件就換" : shown.pair && shown.way !== "look" ? `第 3、4 道各來一件，右臂連著${shown.way === "dry" ? "走，不開吸盤" : "吸"}` : RUN_WAYS[shown.way].tip}</p>}
        <h2>辨識模型</h2>
        <div className="model-row"><select aria-label="辨識模型" value={now} disabled={running || busy || loading || !models} onChange={(event) => pick(event.target.value)}>
          {!now && <option value="">{models ? "選一個" : "讀取中"}</option>}{(models || []).map((one) => <option key={one.id} value={one.id}>{one.name}</option>)}</select>
          <button type="button" className="soft" disabled={running || busy || loading || !models} onClick={() => file.current?.click()}>{loading ? <LoaderCircle size={18} className="spin" /> : <FolderInput size={18} />}匯入</button>
          <input ref={file} type="file" accept=".pt" hidden aria-label="匯入模型檔" onChange={(event) => { const [picked] = event.target.files; event.target.value = ""; bring(picked); }} /></div>
        {!running && <p className={`tip ${came ? "good" : ""}`} role="status">{loading ? "檢查模型中" : came || "匯入 .pt 檔，只用信得過的人給的"}</p>}
        {conf && limits && CONF_ROWS.map(([key, name]) => (
          <label className="line" key={key}><span>{name}</span>
            <input type="range" aria-label={`${name}信心值`} min={limits[key][0]} max={limits[key][1]} step={0.05} value={conf[key]} onChange={(event) => { const next = { ...conf, [key]: Number(event.target.value) }; setConf(next); sendConf(next); }} />
            <output>{Math.round(conf[key] * 100)}%</output></label>
        ))}
        <div className="seg full" role="group" aria-label="微調">{Object.entries(TUNES).filter(([id]) => id !== "extra" || pair).map(([id, one]) => <button type="button" key={id} aria-pressed={kind === id} onClick={() => setKind(id)}>{one.name}</button>)}</div>
        {ARMS.filter((arm) => arm in draft[kind]).map((arm) => (
          <div className={`lead-row arm-${arm} ${inside(kind, draft[kind][arm]) ? "" : "bad"}`} key={`${kind}.${arm}`}><b>{ARM_NAMES[arm]}</b>
            <button type="button" className="icon-button" aria-label={`${ARM_NAMES[arm]}${tune.name}少 ${tune.step} ${tune.unit}`} disabled={leadLocked} onClick={() => nudge(arm, -1)}><Minus size={18} /></button>
            <NumberField label={`${ARM_NAMES[arm]}${tune.name}`} unit={tune.unit} step={tune.step} value={draft[kind][arm]} disabled={leadLocked} onChange={(value) => change(arm, value)} />
            <button type="button" className="icon-button" aria-label={`${ARM_NAMES[arm]}${tune.name}多 ${tune.step} ${tune.unit}`} disabled={leadLocked} onClick={() => nudge(arm, 1)}><Plus size={18} /></button></div>
        ))}
        <p className="tip">{leadLocked ? "現在不能改，等啟動好或結束運轉" : kind === "side" ? `吸歪往 Y−（右側鐵邊）就加，往 Y＋ 就減${running ? "。下一件就用" : ""}` : kind === "extra" ? `雙道的第 4 道再多提前：太早就減，太晚就加${running ? "。下一件就用" : ""}` : `太早吸就減，太晚就加${belt ? `。0.1 秒約 ${(belt / 10).toFixed(1)} mm` : ""}${running ? "。下一件就用" : ""}`}</p>
        {why && <p className="tip bad" role="alert">{why}</p>}
      </div>
      <footer>{running ? <p className="locked"><Lock size={18} />{canSwitch ? "" : "模式、"}模型、速度：結束後再改</p>
        : <button type="button" className="soft wide" disabled={!onMore} onClick={onMore || undefined}><Gauge size={18} />帶速、速度、高度</button>}</footer>
    </ToolCard>
  );
}
