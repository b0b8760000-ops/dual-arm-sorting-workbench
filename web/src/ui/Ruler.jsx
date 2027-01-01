import { useRef } from "react";
import { Minus, Plus } from "lucide-react";
import { EDGE, INNER, LANES } from "../scene/layout.js";
import { LANE_NAMES } from "./words.js";
import { NumberField } from "./NumberField.jsx";

const RAISED = 38, FROM = INNER - RAISED - 8, TALL = 168; // RAISED：凸起的鐵邊有多寬，只用來畫圖
const half = (value) => Math.round(value * 2) / 2;

/**
 * 從上面看的皮帶剖面＋一把尺。裡面的數字是程式的 Y（鐵邊內側是 INNER）；zero 是尺的 0 擺在哪（INNER＝頂住鐵邊內側，綠帶邊＝沒頂住）。
 * edge：{ near, far, total } 綠帶從、綠帶到、全寬。lines：[{ id, name, value }]；fills：[{ id, y0, y1, color, bad }]
 * sizes：直接打數字的格子 [{ id, name, value }]；給了就不出現微調那一排。
 */
export function Ruler({ lines, fills = [], picked, onPick, onChange, edge, zero = 0, sizes = null, onSize }) {
  const svg = useRef(null), drag = useRef(null);
  const near = edge.near ?? EDGE.near, far = Math.max(near + 1, edge.far ?? EDGE.far), total = Math.max(far, edge.total ?? far);
  const end = Math.max(EDGE.total, total), span = end + RAISED + 8 - FROM, at = (y) => y - FROM;
  const snap = (value) => half(Math.min(end, Math.max(INNER, value)));
  const where = (event) => { const rect = svg.current.getBoundingClientRect(); return ((event.clientX - rect.left) / rect.width) * span + FROM; };
  const empty = lines.find((line) => line.value === null);
  const chosen = lines.find((line) => line.id === picked && line.value !== null) || null;
  const down = (event) => {
    const y = where(event), close = lines.filter((line) => line.value !== null && Math.abs(line.value - y) < 9).sort((a, b) => Math.abs(a.value - y) - Math.abs(b.value - y))[0];
    const line = close || empty;
    if (!line) return;
    if (!close) onChange(line.id, snap(y));
    onPick(line.id);
    drag.current = line.id;
    svg.current.setPointerCapture(event.pointerId);
  };
  const long = Math.floor((Math.max(total, far) - zero) / 10) * 10; // 尺畫到最後一個 10
  const size = (y0, y1, name) => <text x={at((y0 + y1) / 2)} y="112" className="lane">{name}{half(y1 - y0)}</text>;
  return (
    <div className="ruler">
      <svg ref={svg} viewBox={`0 0 ${span} ${TALL}`} role="group" aria-label={zero > INNER ? "從綠帶邊量的尺" : "從鐵邊量的尺"}
        onPointerDown={down} onPointerMove={(event) => { if (drag.current) onChange(drag.current, snap(where(event))); }} onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }}>
        <rect x={at(INNER - RAISED)} y="56" width={RAISED} height="100" rx="2" fill="#8f9baa" /><rect x={at(total)} y="56" width={RAISED} height="100" rx="2" fill="#8f9baa" />
        <text x={at(INNER - RAISED / 2)} y="110" className="lane">鐵邊</text><text x={at(total + RAISED / 2)} y="110" className="lane">鐵邊</text>
        <rect x={at(INNER)} y="56" width={Math.max(0, near - INNER)} height="100" fill="#d3dae2" />
        <rect x={at(far)} y="56" width={total - far} height="100" fill="#d3dae2" />
        <rect x={at(near)} y="56" width={far - near} height="100" fill="#2f7d54" />
        {!fills.length && <g className="widths">{near - INNER > 22 && size(INNER, near, "")}{size(near, far, "綠帶 ")}{total - far > 22 && size(far, total, "")}</g>}
        {fills.map((lane) => <g key={lane.id}>
          <rect x={at(lane.y0)} y="56" width={Math.max(0, lane.y1 - lane.y0)} height="100" fill={lane.bad ? "#e02d33" : lane.color} opacity="0.92" />
          <text x={at((lane.y0 + lane.y1) / 2)} y="102" className="lane">{LANE_NAMES[lane.id].replace(/ /g, "")}</text><text x={at((lane.y0 + lane.y1) / 2)} y="117" className="lane size">{lane.y1 - lane.y0}</text>
        </g>)}
        <rect x={at(zero)} y="26" width={Math.max(1, total - zero)} height="26" rx="2" fill="#ffd35c" />
        {Array.from({ length: Math.max(0, long / 10) + 1 }, (_, index) => index * 10).map((y) => <g key={y}><line x1={at(zero + y)} x2={at(zero + y)} y1={52} y2={y % 50 ? 47 : 42} stroke="#3b3f46" strokeWidth="0.8" />{y > 0 && y % 50 === 0 && <text x={Math.min(at(zero + y), span - 10)} y="38" className="tick">{y}</text>}</g>)}
        <line x1={at(zero)} x2={at(zero)} y1="22" y2="160" stroke="#f08c00" strokeWidth="2.4" /><text x={at(zero) + 2} y="17" className="zero">{zero > INNER ? "尺的 0 在綠帶邊" : "尺的 0 在鐵邊內側"}</text>
        {lines.filter((line) => line.value !== null).map((line) => (
          <g key={line.id} className={`line-mark ${line.id === picked ? "on" : ""}`}>
            <line x1={at(line.value)} x2={at(line.value)} y1="42" y2="160" /><circle cx={at(line.value)} cy="146" r="6.5" />
          </g>
        ))}
      </svg>
      {sizes ? <div className="ruler-row sizes">{sizes.map((one) => <label key={one.id}><span>{one.name}</span><NumberField label={one.name} unit="mm" step={0.5} value={one.value} onChange={(value) => onSize(one.id, value)} /></label>)}</div> : (
        <div className="ruler-row">
          {empty ? <p className="tip"><span>點圖放線：<b>{empty.name}</b></span></p> : <p className="tip">拖線或用右邊微調</p>}
          <div className="fine">
            <button type="button" className="icon-button" aria-label="少 0.5" disabled={!chosen} onClick={() => onChange(chosen.id, snap(chosen.value - 0.5))}><Minus size={18} /></button>
            <input type="number" step="0.5" disabled={!chosen} value={chosen ? half(chosen.value - zero) : ""} aria-label={chosen ? `${chosen.name}（mm）` : "還沒選線"} onChange={(event) => { if (event.target.value !== "") onChange(chosen.id, snap(Number(event.target.value) + zero)); }} />
            <button type="button" className="icon-button" aria-label="多 0.5" disabled={!chosen} onClick={() => onChange(chosen.id, snap(chosen.value + 0.5))}><Plus size={18} /></button><span>mm</span>
          </div>
        </div>
      )}
    </div>
  );
}
export const laneColor = Object.fromEntries(LANES.map((lane) => [lane.id, lane.color]));
