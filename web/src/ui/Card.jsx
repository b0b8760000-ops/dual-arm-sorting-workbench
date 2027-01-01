import { Check, LoaderCircle } from "lucide-react";
import { CHECK_ICONS } from "./icons.jsx";

/** 有框線＝點了就做，和黑色大按鈕走同一條路；onTap 是 null 就只是顯示。 */
export function tapProps(onTap, label) {
  if (!onTap) return {};
  return { role: "button", tabIndex: 0, "aria-label": label, onClick: onTap, onKeyDown: (event) => { if (event.target === event.currentTarget && !event.repeat && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); onTap(); } } };
}

/** 一張卡：圖示、名稱、狀態。有 onClick 才有框線；off 是現在不能點。 */
export function Card({ icon: Icon, name, state, tone = "idle", spin, tick, onClick, label, pressed, off }) {
  const inside = (
    <>
      <span className="card-icon">{spin ? <LoaderCircle className="spin" size={26} /> : <Icon size={26} />}{tick && <b className="card-tick"><Check size={13} strokeWidth={4} /></b>}</span>
      <strong>{name}</strong>
      <small>{state}</small>
    </>
  );
  return onClick
    ? <button type="button" className={`card ${off ? "off" : "tap"} ${tone}`} onClick={off ? undefined : onClick} aria-disabled={off || undefined} aria-label={label} aria-pressed={pressed}>{inside}</button>
    : <div className={`card ${tone}`}>{inside}</div>;
}

/** 要人親自確認的卡；程式不會代勾。 */
export function CheckCard({ check, on, onToggle, nudge }) {
  const Icon = CHECK_ICONS[check.id];
  return (
    <button type="button" className={`card check ${on ? "ok" : "idle"} ${!on && nudge ? "nudge" : ""}`} key={nudge}
      aria-pressed={on} title={check.hint} onClick={() => onToggle(check.id)}>
      <span className="card-icon"><Icon size={26} />{on && <b className="card-tick"><Check size={13} strokeWidth={4} /></b>}</span>
      <strong>{check.name}</strong>
      <small>{on ? "已確認" : "點一下確認"}</small>
    </button>
  );
}

export function MainButton({ label, icon: Icon, busy, onClick, wait, big, tone = "" }) {
  return (
    <button type="button" className={`main ${tone} ${wait ? "wait" : ""} ${big ? "big" : ""}`} aria-disabled={busy || undefined} aria-busy={busy || undefined}
      onClick={busy ? undefined : onClick}>
      {busy ? <LoaderCircle className="spin" size={24} /> : <Icon size={24} />}<span>{label}</span>
    </button>
  );
}
export function SideButton({ icon: Icon, label, onClick }) {
  return <button type="button" className="side-button" onClick={onClick}><Icon size={19} />{label}</button>;
}
