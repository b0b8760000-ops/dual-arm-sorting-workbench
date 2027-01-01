import { useEffect, useRef, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { look } from "../data/look.js";

// 瀏覽器一次只開 6 條連線：影像最多用 2 條，其餘留給手臂指令
let open = 0;
const line = [];
const enter = (go) => { if (open < 2) { open += 1; go(); } else line.push(go); };
const leave = () => { const go = line.shift(); if (go) go(); else open -= 1; };

/** 後端送來的鏡頭影像，一張接一張：上一張到了才要下一張，every 是中間休息幾毫秒。wide：小畫面只要幾像素寬。lines：沒在辨識時也畫出四道。假資料時不出現，由 3D 畫。 */
export function LiveImage({ camera, every = 30, wide = 0, lines = false }) {
  const image = useRef(null), [seen, setSeen] = useState(false), [old, setOld] = useState(false); // old：幾秒沒有新的，停在最後一張
  const on = Boolean(look.frames);
  useEffect(() => {
    if (!on) return undefined;
    const picture = image.current;
    let timer = 0, count = 0, holding = false, gone = false, last = Date.now();
    const free = () => { if (holding) { holding = false; leave(); } };
    const load = () => { if (gone) { leave(); return; } holding = true; count += 1; picture.src = look.frames(camera, `${Date.now()}.${count}`, wide, lines); }; // 新的到之前，舊的會留著，不會閃
    const next = () => enter(load);
    picture.onload = () => { free(); last = Date.now(); setSeen(true); setOld(false); timer = setTimeout(next, every); };
    picture.onerror = () => { free(); if (Date.now() - last > 3000) setOld(true); timer = setTimeout(next, 300); }; // 偶爾一張拿不到：留著上一張
    setSeen(false); setOld(false);
    next();
    return () => { gone = true; free(); clearTimeout(timer); picture.onload = null; picture.onerror = null; };
  }, [camera, on, every, wide, lines]);
  // 還沒有畫面時蓋住：底下是 3D，露出來會被當成鏡頭
  return on ? <><img className="live-image" ref={image} alt="" draggable="false" style={seen ? undefined : { visibility: "hidden" }} />{(!seen || old) && <span className={`live-cover ${seen ? "old" : ""}`} role="status" aria-label={seen ? "沒有新畫面" : "等畫面"}><LoaderCircle size={24} className="spin" /></span>}</> : null;
}
