import type { Pond } from './api'

export interface DonutSegment {
  label: string
  value: number
  color: string
}

export function DonutChart({
  segments,
  centerValue,
  centerLabel,
  ariaLabel,
}: {
  segments: DonutSegment[]
  centerValue: string
  centerLabel: string
  ariaLabel: string
}) {
  const valid = segments.filter(s => s.value > 0)
  const total = valid.reduce((sum, s) => sum + s.value, 0)
  const r = 34
  const circ = 2 * Math.PI * r

  const arcs = valid.reduce<{ seg: DonutSegment; len: number; offset: number }[]>((acc, seg) => {
    const prev = acc.length ? acc[acc.length - 1] : null
    const offset = prev ? prev.offset + prev.len : 0
    const len = total > 0 ? (seg.value / total) * circ : 0
    return [...acc, { seg, len, offset }]
  }, [])

  return (
    <div className="donut-wrap" role="img" aria-label={ariaLabel}>
      <div className="donut-svg-box">
        <svg viewBox="0 0 92 92" className="donut-svg">
          <circle
            cx="46"
            cy="46"
            r={r}
            fill="none"
            stroke="rgba(182, 200, 215, 0.12)"
            strokeWidth="10"
          />
          {arcs.map(({ seg, len, offset }) => (
            <circle
              key={seg.label}
              cx="46"
              cy="46"
              r={r}
              fill="none"
              stroke={seg.color}
              strokeWidth="10"
              strokeDasharray={`${len} ${circ}`}
              strokeDashoffset={-offset}
              transform="rotate(-90 46 46)"
            />
          ))}
        </svg>
        <div className="donut-center">
          <strong>{centerValue}</strong>
          <span>{centerLabel}</span>
        </div>
      </div>
      <div className="donut-legend">
        {segments.map(seg => (
          <div className="donut-legend-row" key={seg.label}>
            <i style={{ background: seg.color }} aria-hidden="true" />
            <span>{seg.label}</span>
            <b>{seg.value}</b>
          </div>
        ))}
      </div>
    </div>
  )
}

export function PondComparisonChart({
  ponds,
  statusRows,
}: {
  ponds: Pond[]
  statusRows: Record<string, any>[]
}) {
  const items = ponds
    .map(p => {
      const st = statusRows.find(r => r.pond_id === p.id)
      const val = st?.latest?.dissolved_oxygen
      const health = String(st?.health ?? 'no_data')
      return {
        id: p.id,
        name: p.name,
        value: typeof val === 'number' && Number.isFinite(val) ? val : null,
        health,
      }
    })

  const maxVal = Math.max(10, ...items.map(i => i.value ?? 0))

  const barColor = (health: string) => {
    if (health === 'critical') return '#F16B7A'
    if (health === 'warning') return '#F5BD38'
    if (health === 'ok') return '#20D6A0'
    return '#54C9F5'
  }

  if (!items.length) {
    return <p className="muted">Add ponds to compare dissolved oxygen levels.</p>
  }

  return (
    <div className="hbar-chart" role="img" aria-label="Pond dissolved oxygen comparison chart">
      {items.map(item => {
        const pct = item.value !== null ? Math.max(3, Math.min(100, (item.value / maxVal) * 100)) : 0
        return (
          <div className="hbar-row" key={item.id}>
            <span className="hbar-label">{item.name}</span>
            <div className="hbar-track">
              {item.value !== null ? (
                <div
                  className="hbar-fill"
                  style={{ width: `${pct}%`, background: barColor(item.health) }}
                />
              ) : null}
            </div>
            <strong className="hbar-val">
              {item.value !== null ? `${item.value.toFixed(2)} mg/L` : 'Unavailable'}
            </strong>
          </div>
        )
      })}
    </div>
  )
}
