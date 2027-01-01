// 少動畫：系統設定或自己開的開關。工作台與展示網共用。
import { useLayoutEffect, useState, useSyncExternalStore } from "react";

const CALM_KEY = "robotarm-v4.calm";
const CALM_QUERY = "(prefers-reduced-motion: reduce)";

export function useCalm() {
  const system = useSyncExternalStore((fn) => {
    const query = matchMedia(CALM_QUERY);
    query.addEventListener("change", fn);
    return () => query.removeEventListener("change", fn);
  }, () => matchMedia(CALM_QUERY).matches);
  const [own, setOwn] = useState(() => { try { return localStorage.getItem(CALM_KEY) === "1"; } catch { return false; } });
  const calm = system || own;
  useLayoutEffect(() => { document.documentElement.toggleAttribute("data-calm", calm); }, [calm]);
  return { calm, system, set(value) { setOwn(value); try { localStorage.setItem(CALM_KEY, value ? "1" : "0"); } catch { /* 不能存就算了 */ } } };
}
