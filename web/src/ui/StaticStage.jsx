import { ArrowRight, Box, Check, CircleOff, Crosshair, Eye, Grab, PackageX, Play, RotateCcw, ScanSearch } from "lucide-react";
import { laneById, shownY } from "../scene/layout.js";
import { PRODUCTS } from "../flow/targets.js";
import { CheckCard, tapProps } from "./Card.jsx";
import { ArmIcon, ProductIcon } from "./icons.jsx";
import { ARM_NAMES, DEVICE_NAMES, LANE_NAMES, PEOPLE, PRODUCT_NAMES, reason, STOPPED } from "./words.js";

export function staticPlan(s) {
  const { phase, actions, job, stopped, people } = s, why = job.note ? reason(job.note, ARM_NAMES[s.arm]) : null;
  if (phase === "pick") return { danger: true, main: { label: "夾取中", busy: true } };
  if (s.busy) return { main: { label: "找物品中", busy: true } };
  if (phase === "found") return { why, danger: true, main: { label: "夾起來", icon: Grab, onClick: actions.pick, wait: !people }, extra: [{ label: "重找", icon: RotateCcw, onClick: actions.retry }] };
  if (phase === "ask") return { main: { label: "吸到，也進盒了", icon: Check, onClick: actions.both }, extra: [{ label: "沒吸到", icon: CircleOff, onClick: actions.missed }, { label: "沒進盒", icon: PackageX, onClick: actions.fell }] };
  if (phase === "miss" || phase === "fall") return { why: phase === "miss" ? "沒吸到：看氣管有沒有漏，再量一次皮帶高度" : "沒進盒：看吸盤有沒有髒，再走一次收集盒", main: { label: "再試一次", icon: RotateCcw, onClick: actions.retry },
    extra: s.quick ? [{ label: "重做這一關", icon: RotateCcw, onClick: actions.redo }] : [] };
  if (s.unchecked) return { why: `${DEVICE_NAMES[`camera.${s.arm}`]}還沒核對`, main: { label: "去核對", icon: ScanSearch, onClick: actions.verify } };
  return { why, main: { label: "放好了，找物品", icon: ScanSearch, onClick: actions.find, wait: !stopped } };
}

/** 四道 × 兩種物品，每種 3 格；亮起的那一格是現在要做的。 */
function Score({ s }) {
  return (
    <table className="score">
      <thead><tr><td />{s.lanes.map((lane) => <th key={lane} scope="col" className={lane === s.lane ? "now" : ""}><i style={{ background: laneById[lane].color }} />{LANE_NAMES[lane]}</th>)}</tr></thead>
      <tbody>{PRODUCTS.map((product) => (
        <tr key={product}><th scope="row"><ProductIcon product={product} size={34} /><span className="sr">{PRODUCT_NAMES[product]}</span></th>
          {s.lanes.map((lane) => { const count = Math.min(s.need, s.count(lane, product)), now = lane === s.lane && product === s.product, misses = s.tries(lane, product).length - s.count(lane, product);
            return <td key={lane} className={now ? "now" : ""} aria-label={`成功 ${count} 次，共要 ${s.need} 次${misses ? `，失敗 ${misses} 次` : ""}`} title={misses ? `失敗 ${misses} 次` : undefined}><span>{Array.from({ length: s.need }, (_, index) => <i key={index} className={index < count ? "ok" : ""} />)}{misses > 0 && <b>{misses}</b>}</span></td>; })}</tr>
      ))}</tbody>
    </table>
  );
}

export function StaticCards({ s }) {
  if (!s.lane) return null;
  const name = PRODUCT_NAMES[s.product];
  const say = {
    lay: [`放${name}到${LANE_NAMES[s.lane]}`, "擺進黃框"],
    found: ["找到了", s.item && `X ${s.item.x}　Y ${shownY(s.item.y)}`],
    pick: [`${ARM_NAMES[s.arm]}夾取中`, `放進${name}盒`],
    ask: ["有沒有吸到、進盒？", "沒有感測器，請看現場"],
    miss: ["沒吸到", "這次不算"], fall: ["沒進盒", "這次不算"],
  }[s.phase];
  const Icon = { ask: Eye, found: Crosshair, miss: CircleOff, fall: PackageX }[s.phase];
  const tap = s.busy || (s.unchecked && s.phase === "lay") ? null : { lay: s.actions.find, found: s.actions.pick }[s.phase] || null;
  return (
    <div className="cards">
      <section className={`panel say ${["miss", "fall"].includes(s.phase) ? "bad" : ""} ${tap ? "tap" : ""}`} aria-live="polite" {...tapProps(tap, s.phase === "lay" ? "放好了，找物品" : "夾起來")}>
        <div className="say-icon">{Icon ? <Icon size={32} /> : <ProductIcon product={s.product} size={64} />}</div>
        {tap && <i className="tap-mark"><Play size={14} fill="currentColor" /></i>}<strong>{say[0]}</strong><small>{say[1]}</small>
        <span className={`route arm-${s.arm}`}>{DEVICE_NAMES[`camera.${s.arm}`]}<ArrowRight size={13} /><ArmIcon size={16} /><ArrowRight size={13} /><Box size={15} /></span>
      </section>
      {s.quick ? <section className="panel quick"><strong>{s.round + 1}/{s.total}</strong><small>每臂夾一次</small></section> : <section className="panel"><Score s={s} /></section>}
      {s.phase === "lay" && !s.unchecked && <CheckCard check={STOPPED} on={s.stopped} onToggle={s.actions.stopped} nudge={s.job.nudge} />}
      {s.phase === "found" && <CheckCard check={PEOPLE} on={s.people} onToggle={s.actions.people} nudge={s.job.nudge} />}
    </div>
  );
}
