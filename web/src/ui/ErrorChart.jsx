/** 誤差圖：每一點差幾 mm，虛線是合格線。超過的變紅；只標核對點與最差的那一點。 */
export function ErrorChart({ rows, blame, height = 104 }) {
  const step = rows.length > 6 ? 34 : 40, left = 30, top = 18, base = height - 20;
  const width = left + rows.length * step + 6;
  const most = Math.max(...rows.map((row) => Math.max(row.error, (row.limit || 0) * 1.25)), 0.5);
  const y = (value) => base - (value / most) * (base - top);
  const groups = rows.reduce((all, row, index) => {
    const last = all[all.length - 1];
    if (last && last.limit === row.limit) last.to = index; else all.push({ limit: row.limit, from: index, to: index });
    return all;
  }, []);
  return (
    <svg className="error-chart" width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img"
      aria-label={`誤差：${rows.map((row) => `${row.id} 差 ${row.error.toFixed(2)} mm`).join("、")}`}>
      <text x="0" y={top - 5} className="axis">mm</text>
      <line x1={left - 6} x2={width} y1={base} y2={base} className="base" />
      {rows.map((row, index) => {
        const x = left + index * step + step / 2 - 6, over = (row.limit && row.error > row.limit) || blame === row.id;
        return (
          <g key={row.id} className={over ? "over" : row.kind}>
            <title>{`${row.id}：差 ${row.error.toFixed(2)} mm${row.limit ? `，合格 ${row.limit} mm 以內` : ""}`}</title>
            <rect x={x - step / 2} y="0" width={step} height={height} fill="transparent" />
            <line x1={x} x2={x} y1={base} y2={y(row.error)} className="stem" />
            <circle cx={x} cy={y(row.error)} r="5.5" className="head" />
            {(row.kind === "check" || over) && <text x={x} y={y(row.error) - 9} className="value">{row.error.toFixed(1)}</text>}
            <text x={x} y={height - 4} className="name">{row.id}</text>
          </g>
        );
      })}
      {groups.filter((group) => group.limit).map((group) => (
        <g key={group.from}>
          <line x1={left + group.from * step - 6} x2={left + (group.to + 1) * step - 6} y1={y(group.limit)} y2={y(group.limit)} className="limit" />
          <text x={left + group.from * step - 9} y={y(group.limit) + 4} className="limit-name">{group.limit}</text>
        </g>
      ))}
    </svg>
  );
}
