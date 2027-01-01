// 展示網的示範：不連任何設備，資料是自己算出來的。真後端也用這一份，所以不放在假資料來源裡。
import { createFakeLine } from "./fake-line.js";
import { LEAD_RIGHT, TRUTH } from "./line-sim.js";

export function createDemoShow(now = () => Date.now()) {
  const kept = new Map(), storage = { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => { kept.set(key, value); } };
  const line = createFakeLine({ storage, now });
  const start = () => line.start({ mode: "show", start: now() - 5000, belt: TRUTH.belt, speed: TRUTH.belt, lead: { ...LEAD_RIGHT }, toBox: true, live: true, auto: true });
  start();
  return { readShow: line.read, restart: start, test: { inject: line.inject, setBroken: line.setBroken } };
}
