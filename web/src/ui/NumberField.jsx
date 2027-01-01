import { useEffect, useState } from "react";

/** 只收數字的欄位：打到一半不亂改，清空就是 null。 */
export function NumberField({ label, unit, value, onChange, step = 1, disabled, autoFocus }) {
  const [text, setText] = useState(value === null || value === undefined ? "" : String(value));
  useEffect(() => { if (Number(text) !== value || text === "") setText(value === null || value === undefined ? "" : String(value)); }, [value]);
  const change = (event) => { const next = event.target.value; setText(next); onChange(next.trim() === "" || !Number.isFinite(Number(next)) ? null : Number(next)); };
  return <span className="number-field"><input type="number" inputMode="decimal" step={step} value={text} disabled={disabled} autoFocus={autoFocus} aria-label={`${label}（${unit}）`} onChange={change} /><small>{unit}</small></span>;
}
