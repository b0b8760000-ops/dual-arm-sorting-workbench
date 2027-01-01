import { useSyncExternalStore } from "react";
import { Check, FilePen, History, X } from "lucide-react";
import { MainButton, SideButton } from "./Card.jsx";
import { fieldName, fieldValue } from "./fields.js";

const nothing = { get: () => null, subscribe: () => () => {} };

/** 寫入動態吸取的設定前：每一欄從多少變多少，按了才寫。 */
export function WriteCard({ asking = nothing }) {
  const job = useSyncExternalStore(asking.subscribe, asking.get);
  if (!job) return null;
  const back = Boolean(job.restore), title = back ? "還原成上一份設定" : job.copy ? "這次運轉用這些值" : "要寫入這一組的設定";
  return (
    <div className="write-back" role="dialog" aria-modal="true" aria-label="要寫入的設定" onKeyDown={(event) => { if (event.key === "Escape") job.answer(false); }}>
      <section className="write-card">
        <header>{back ? <History size={24} /> : <FilePen size={24} />}<strong>{title}</strong><em>{job.changes.length} 欄</em></header>
        <div className="write-rows"><table><thead><tr><th scope="col">欄位</th><th scope="col">現在</th><th scope="col">改成</th></tr></thead>
          <tbody>{job.changes.map((one) => <tr key={one.field}><th scope="row" title={one.field}>{fieldName(one.field)}</th><td>{fieldValue(one.from, one.field)}</td><td><b>{fieldValue(one.to, one.field)}</b></td></tr>)}</tbody></table></div>
        <p className="tip">{back ? "現在這份會留著；量測結果一起回去，動態要重驗" : job.copy ? "「原本」那組的檔案不會改" : "寫入前會留一份舊的；別組不會動"}</p>
        <footer><MainButton label={back ? "還原" : job.copy ? "用這些值" : "寫入"} icon={back ? History : Check} onClick={() => job.answer(true)} autoFocus /><SideButton label="先不要" icon={X} onClick={() => job.answer(false)} /></footer>
      </section>
    </div>
  );
}
