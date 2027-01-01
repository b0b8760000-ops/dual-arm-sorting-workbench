import { LoaderCircle, Lock } from "lucide-react";
import { CheckCard } from "./Card.jsx";
import { PEOPLE, TURNING } from "./words.js";

/** 同一個網址加 #show，開在另一個視窗；資料和工作台是同一份。 */
export const openShow = () => window.open(`${location.pathname}${location.search}#show`, "robotarm-show");

/** 工作台的展示頁：啟動和結束都在這裡，展示網只看。 */
export function LaunchCards({ running, unlocked, view, turning, people, onTurning, onPeople, nudge }) {
  if (running) return <div className="cards"><section className="panel say launch"><div className="say-icon"><LoaderCircle size={32} className="spin" /></div><strong>產線運轉中</strong><small>檢測 {view?.total ?? 0} 件</small></section></div>;
  if (!unlocked) return <div className="cards"><section className="panel say launch"><div className="say-icon"><Lock size={30} /></div><strong>還不能運轉</strong><small>第 8 關過了才能啟動</small></section></div>;
  return <div className="cards"><CheckCard check={TURNING} on={turning} onToggle={onTurning} nudge={nudge} /><CheckCard check={PEOPLE} on={people} onToggle={onPeople} nudge={nudge} /></div>;
}
