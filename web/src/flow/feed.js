// 一直問後端「產線現在怎樣」，並決定畫面播到第幾秒。工作台與展示網各開一個，資料來源相同，所以兩邊一致。
// 畫面固定晚一點點播（delay），動作才不會一頓一頓；但永遠不超過最後收到的資料，資料停了畫面就停。
const LATE = 900;

export function createFeed({ read, now = () => performance.now(), wall = () => Date.now(), every = 500, limit = 3000, delay = LATE, visible = () => typeof document === "undefined" || !document.hidden }) {
  const listeners = new Set();
  let snap = null, broken = null, head = 0, base = null; // base：第 0 秒是 now() 的哪一刻
  let good = 0, goodWall = null, timer = 0, asking = 0, turn = 0, on = false;
  const tell = () => listeners.forEach((fn) => fn());

  /** 播到第幾秒。 */
  function playhead() {
    if (!snap?.run || broken) return head;
    const guess = ((now() - base - delay) / 1000) * snap.rate;
    head = Math.min(snap.t, Math.max(head, guess));
    return head;
  }
  function stopAt(why) { if (broken) return; playhead(); broken = { why, at: goodWall }; }
  /** 後端有回，但裡面說辨識停了。結束中、已結束都不算。 */
  const problemOf = ({ run, running, quiet }) => (!run || run.endedAt !== null || run.ending ? null : !running.vision ? "vision-down" : quiet > limit / 1000 ? "vision-quiet" : null);

  function accept(next) {
    good = now(); goodWall = wall();
    const zero = good - (next.t / next.rate) * 1000;
    if (next.run?.id !== snap?.run?.id) { head = 0; base = zero; if (next.run && next.t > 2 * next.rate) head = Math.max(0, next.t - (delay / 1000) * next.rate); }
    else if (next.run?.endedAt === null || base === null) base = broken ? zero : Math.min(base ?? zero, zero);
    const why = problemOf(next);
    if (why) stopAt(why); else broken = null;
    snap = next;
    tell();
  }
  function ask() {
    const mine = (turn += 1);
    asking = now();
    read().then((next) => { if (on && mine === turn) { asking = 0; accept(next); } }, () => { if (mine === turn) asking = 0; });
  }
  function tick() {
    if (!visible()) { good = now(); return; } // 分頁藏起來時瀏覽器會變慢，不算中斷
    if (now() - good > limit && !broken) { stopAt("no-answer"); tell(); }
    if (!asking || now() - asking > limit) ask();
  }
  return {
    start() { if (on) return; on = true; good = now(); goodWall = wall(); tick(); timer = setInterval(tick, every); },
    stop() { on = false; turn += 1; asking = 0; clearInterval(timer); },
    tick, playhead,
    get snap() { return snap; },
    get broken() { return broken; },
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
  };
}
