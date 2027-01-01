// 第 3～6 關共用：一次只做一件事、沒連好先補連線、沒確認就提醒、失敗留下原因。
import { useRef, useState } from "react";

export function useJob({ devices, ready, busy, onNeedConnection }) {
  const [note, setNote] = useState(null); // 被退回的原因
  const [nudge, setNudge] = useState(0); // 還沒確認就按：讓該按的卡晃一下
  const lock = useRef(false), [working, setWorking] = useState(false); // working：送出去到有結果為止，中間不閃回上一個按鈕
  /** 做完回傳結果；沒做成回傳 null。sure：需要人確認的事都確認了沒。 */
  async function act(make, sure = true) {
    if (lock.current || busy || devices.dynamic) return null;
    if (!ready) { onNeedConnection(); return null; }
    if (!sure) { setNudge((n) => n + 1); return null; }
    lock.current = true;
    setWorking(true);
    setNote(null);
    try {
      const result = await make();
      if (result.ok) return result;
      if (!result.cancelled) setNote(result.failures[0]);
      return null;
    } catch (error) {
      console.error(error);
      setNote({ code: "no-answer" });
      return null;
    } finally {
      lock.current = false;
      setWorking(false);
    }
  }
  return { act, working, note, setNote, nudge, remind: () => setNudge((n) => n + 1) };
}
