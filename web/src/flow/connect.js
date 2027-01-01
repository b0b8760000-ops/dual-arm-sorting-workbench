// 第 1 關「連線」走到哪一步：完全由設備狀態推得，重新整理後也會回到同一步。
import { ARM_IDS, armsHome, armsLinked, CAMERA_IDS, camerasReady } from "../data/contract.js";

/** checks → cameras → arms → home → verify → done */
export function connectStep(state, passed) {
  if (passed) return "done";
  if (!state.claimed) return "checks";
  if (!camerasReady(state)) return "cameras";
  if (!armsLinked(state)) return "arms";
  if (!armsHome(state)) return "home";
  return "verify";
}

/** 目前壞掉的設備，例：[{ device: "arm.left", code: "arm-unreachable" }] */
export function connectFailures(state) {
  const list = [];
  for (const id of CAMERA_IDS) if (state.cameras[id].state === "fail") list.push({ device: `camera.${id}`, code: "camera-missing" });
  for (const id of ARM_IDS) {
    if (state.arms[id].link === "lost") list.push({ device: `arm.${id}`, code: "arm-lost" });
    else if (state.arms[id].link === "fail") list.push({ device: `arm.${id}`, code: "arm-unreachable" });
    else if (state.arms[id].home === "fail") list.push({ device: `arm.${id}`, code: "home-failed" });
  }
  return list;
}

export const connectBusy = (state) => CAMERA_IDS.some((id) => state.cameras[id].state === "busy")
  || ARM_IDS.some((id) => state.arms[id].link === "busy" || state.arms[id].home === "busy");
