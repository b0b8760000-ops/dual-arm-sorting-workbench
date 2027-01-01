// React 這邊用的運轉資料：feed 給 3D 每一格問，view 給畫面上的字（一秒約 8 次，沒變就不重畫）。
import { useEffect, useRef, useState } from "react";
import { createFeed } from "./feed.js";
import { viewAt } from "./show-view.js";

export function useFeed(read, on) {
  const reader = useRef(read);
  reader.current = read;
  const [feed] = useState(() => createFeed({ read: () => reader.current() }));
  const [shown, setShown] = useState({ view: null, snap: null, broken: null });
  useEffect(() => {
    if (!on) return undefined;
    let key = "";
    const show = () => {
      const { snap, broken } = feed, view = snap && viewAt(snap, feed.playhead());
      // 逐格在變的秒數不算；其餘有變才重畫
      const next = JSON.stringify([view && { ...view, t: 0 }, snap && { ...snap, t: 0, items: 0, counts: 0, arms: 0 }, broken]);
      if (next !== key) { key = next; setShown({ view, snap, broken }); }
    };
    feed.start();
    const stop = feed.subscribe(show), timer = setInterval(show, 125);
    return () => { stop(); clearInterval(timer); feed.stop(); };
  }, [feed, on]);
  return { feed, ...shown };
}
