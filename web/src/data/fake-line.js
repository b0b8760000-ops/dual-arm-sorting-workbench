// 假產線放在瀏覽器存檔裡：工作台寫、展示網讀，像同一個後端。沒有計時器，畫面沒開也會照時間往前。
import { restoreProgress } from "../flow/progress.js";
import { STAGE, stepAt } from "../flow/show-view.js";
import { lineTime, msToFinish, snapshot, trace } from "./line-sim.js";

export const PROGRESS_KEY = "robotarm-v4.progress";
const LINE_KEY = "robotarm-v4.fake-line.1", BROKEN_KEY = "robotarm-v4.fake-broken";
export const RATES = Object.freeze({ show: 2.5, test: 4 }); // 假資料加快播放
/** 能塞進運轉裡的狀況。bad：只會發生在瑕疵品上。 */
export const LINE_FAULTS = Object.freeze({ "line.late": { kind: "late", bad: true }, "line.slip": { kind: "slip", bad: true }, "line.blur": { kind: "blur" },
  "line.arm.left": { kind: "arm", bad: true, arm: "left" }, "line.arm.right": { kind: "arm", bad: true, arm: "right" } });

export function createFakeLine({ storage, now }) {
  const get = (key) => { try { return JSON.parse(storage.getItem(key)); } catch { return null; } };
  const put = (key, value) => { try { storage.setItem(key, JSON.stringify(value)); } catch { /* 存不進去就算了 */ } };
  const run = () => get(LINE_KEY);
  const change = (patch) => { const old = run(); if (old) put(LINE_KEY, { ...old, ...patch }); };
  const over = (one) => snapshot(one, now()).run.endedAt !== null;

  return {
    run,
    active() { const one = run(); return Boolean(one) && !over(one); },
    start(options) {
      const mode = options.mode, id = `run-${now().toString(36)}`;
      put(LINE_KEY, { id, mode, start: now(), rate: RATES[mode === "show" ? "show" : "test"], toBox: true, live: false, auto: false, placed: [], quirks: {}, endAt: null, abortAt: null, ...options });
      return id;
    },
    /** 有人放了一件。 */
    place(piece, quirk) { const one = run(); if (one) change({ placed: [...one.placed, { ...piece, quirk, born: lineTime(one, now()) + 0.2 + (piece.wait || 0) }] }); },
    end() { const one = run(); if (one && one.endAt === null) change({ endAt: lineTime(one, now()) }); },
    msLeft() { const one = run(); return one ? msToFinish(one, now()) ?? 0 : 0; },
    /** 後端或手臂突然沒了。 */
    abort(as) { const one = run(); if (one && !over(one)) change({ abortAt: lineTime(one, now()), abortAs: as || null }); },
    /** 運轉中塞一個狀況：給還來得及的下一件。沒有適合的就回 false。 */
    inject(key) {
      const one = run(), want = LINE_FAULTS[key];
      if (!one || !want || over(one)) return false;
      const t = lineTime(one, now());
      const row = trace(one, t + 80).rows.find((item, k) => {
        const quirk = one.auto ? one.quirks[k] : one.placed[k].quirk, fire = stepAt(item, STAGE.down);
        if (quirk || (want.bad && !item.fake.bad) || (want.arm && item.arm !== want.arm) || (want.bad && !item.arm)) return false;
        return want.kind === "blur" ? item.seen.t > t + 0.5 : fire !== null && fire > t + 2;
      });
      if (!row) return false;
      const k = row.id - 1;
      change(one.auto ? { quirks: { ...one.quirks, [k]: want.kind } } : { placed: one.placed.map((piece, index) => (index === k ? { ...piece, quirk: want.kind } : piece)) });
      return true;
    },
    isBroken: () => get(BROKEN_KEY) === true,
    setBroken: (value) => put(BROKEN_KEY, value === true),
    peek: () => { const one = run(); return one ? snapshot(one, now()) : { issues: [] }; },
    /** GET 運轉資料。資料中斷時一直不回答，像網路斷掉。 */
    read() {
      if (get(BROKEN_KEY) === true) return new Promise(() => {});
      const one = run(), unlocked = restoreProgress(get(PROGRESS_KEY)).stages.dynamic.status === "passed";
      const nothing = { run: null, t: 0, rate: 1, counts: { ok: 0, ng: 0, unknown: 0 }, arms: { right: { done: 0, missed: 0 }, left: { done: 0, missed: 0 } }, boxes: {}, missed: {}, items: [], issues: [], running: { vision: false, arm: false }, quiet: 0, values: null };
      return Promise.resolve({ ...(one ? snapshot(one, now()) : nothing), unlocked });
    },
  };
}

/** 展示網用的資料來源：只有讀，沒有任何會讓設備動或寫設定的函式。 */
export function createFakeShowSource({ storage = globalThis.localStorage, now = () => Date.now() } = {}) {
  const line = createFakeLine({ storage, now });
  return { fake: true, readShow: line.read, test: { inject: line.inject, isBroken: line.isBroken, setBroken: line.setBroken } };
}
