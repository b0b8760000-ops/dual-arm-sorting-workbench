import { AppWindow, Wind, Cable, Camera, CirclePause, Crosshair, DoorOpen, Grab, Hand, Move3d, OctagonAlert, PackageX, Plug, Power, RefreshCw, Ruler, ScanSearch, Timer, Usb } from "lucide-react";

/** 手臂圖示（lucide 沒有）：同樣的線條粗細與圓角。 */
export function ArmIcon({ size = 24, strokeWidth = 2, ...rest }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={strokeWidth}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" {...rest}>
      <path d="M3 21h9" /><path d="M7.5 21v-4" /><circle cx="7.5" cy="15" r="2" />
      <path d="M8.2 13.1 11 6.8" /><circle cx="11.8" cy="5" r="2" /><path d="m13.7 5.6 4.8 1.7v3.2" /><path d="M16 13.5c0-1.7 1-3 2.5-3s2.5 1.3 2.5 3" />
    </svg>
  );
}

/** 物品：立可帶、橡皮擦；bad 加一條黑線。 */
export function ProductIcon({ product, bad, size = 36 }) {
  return (
    <svg className="product" width={size} height={size * 0.6} viewBox="0 0 60 36" aria-hidden="true">
      {product === "tape"
        ? <><rect x="10" y="8" width="48" height="20" rx="8" fill="#a9d6ef" /><rect x="2" y="10" width="13" height="16" rx="4" fill="#fff" stroke="#a9b4c4" strokeWidth="1.5" /><circle cx="36" cy="18" r="6" fill="#4d9fd0" /></>
        : <><rect x="8" y="8" width="44" height="20" rx="4" fill="#fff" stroke="#a9b4c4" strokeWidth="1.5" /><rect x="24" y="7" width="29" height="22" rx="3" fill="#49a6a0" /></>}
      {bad && <path d={product === "tape" ? "M50 8v20" : "M16 8v20"} stroke="#15181d" strokeWidth="4" />}
    </svg>
  );
}

export const STAGE_ICONS = { connect: Plug, manual: Move3d, camera: Camera, arm: Crosshair, static: Grab, vision: ScanSearch, timing: Timer, dynamic: ArmIcon };
export const CHECK_ICONS = { program: AppWindow, camera: Camera, people: DoorOpen, estop: OctagonAlert, air: Wind, ruler: Ruler, hand: Hand, stopped: CirclePause, turning: RefreshCw };
export const FIX_ICONS = { cable: Cable, port: Usb, power: Power, clear: PackageX };
