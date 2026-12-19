import { useEffect, useMemo, useState } from 'react'
import { api, type Pond, type Reading } from './api'

type MetricKey = 'dissolved_oxygen' | 'ph' | 'temperature'

const METRICS: { key: MetricKey; label: string; unit: string; color: string }[] = [
  { key: 'dissolved_oxygen', label: 'Dissolved Oxygen', unit: 'mg/L', color: '#20D5DB' },
  { key: 'ph', label: 'pH', unit: '', color: '#00CBA5' },
  { key: 'temperature', label: 'Temperature', unit: '°C', color: '#F5BD38' },
]

export function WaterQualityChart({
  ponds,
  token,
  reload,
}: {
  ponds: Pond[]
  token: string
  reload: number
}) {
  const [pondId, setPondId] = useState<number>(ponds[0]?.id ?? 0)
  const [days, setDays] = useState<number>(7)
  const [active, setActive] = useState<MetricKey>('dissolved_oxygen')
  const [readings, setReadings] = useState<Reading[] | null>(null)
  const [error, setError] = useState('')
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)
  const [anchorNow, setAnchorNow] = useState<number>(0)

  const selectedPondId = ponds.some(p => p.id === pondId) ? pondId : (ponds[0]?.id ?? 0)

  useEffect(() => {
    if (!selectedPondId) return
    let live = true
    const controller = new AbortController()
    api<Reading[]>(`/ponds/${selectedPondId}/readings?limit=500`, token, { signal: controller.signal })
      .then(rows => {
        if (live) {
          setReadings(rows)
          setAnchorNow(Date.now())
          setError('')
          setHoverIdx(null)
        }
      })
      .catch(e => {
        if (live && !(e instanceof DOMException && e.name === 'AbortError')) {
          setError((e as Error).message)
          setReadings([])
        }
      })
    return () => {
      live = false
      controller.abort()
    }
  }, [selectedPondId, token, reload])

  const latestTs = useMemo(() => {
    if (!readings || !readings.length) return 0
    return Math.max(...readings.map(r => Date.parse(r.ts)).filter(Number.isFinite))
  }, [readings])

  const isHistorical = latestTs > 0 && anchorNow > 0 && anchorNow - latestTs > 86_400_000

  const filtered = useMemo(() => {
    if (!readings || !readings.length) return []
    if (days === 0) return readings
    const endTs = latestTs || anchorNow
    const cutoff = endTs - days * 86_400_000
    return readings.filter(r => Date.parse(r.ts) >= cutoff)
  }, [readings, days, latestTs, anchorNow])

  const metric = METRICS.find(m => m.key === active) ?? METRICS[0]
  const points = useMemo(
    () =>
      filtered
        .map(r => ({ ts: r.ts, value: r[active] }))
        .filter((p): p is { ts: string; value: number } => typeof p.value === 'number' && Number.isFinite(p.value)),
    [filtered, active],
  )

  const W = 680
  const H = 220
  const PAD_L = 48
  const PAD_R = 16
  const PAD_T = 16
  const PAD_B = 34
  const plotW = W - PAD_L - PAD_R
  const plotH = H - PAD_T - PAD_B

  const minVal = points.length ? Math.min(...points.map(p => p.value)) : 0
  const maxVal = points.length ? Math.max(...points.map(p => p.value)) : 1
  const span = maxVal - minVal || 1
  const yMin = minVal - span * 0.1
  const yMax = maxVal + span * 0.1
  const ySpan = yMax - yMin || 1

  const coords = points.map((p, i) => {
    const x = PAD_L + (points.length === 1 ? plotW / 2 : (i / (points.length - 1)) * plotW)
    const y = PAD_T + plotH - ((p.value - yMin) / ySpan) * plotH
    return { x, y, ...p }
  })

  const linePath = coords.reduce((acc, c, i) => {
    if (i === 0) return `M${c.x.toFixed(1)},${c.y.toFixed(1)}`
    const prev = coords[i - 1]
    const cx = ((prev.x + c.x) / 2).toFixed(1)
    return `${acc} C${cx},${prev.y.toFixed(1)} ${cx},${c.y.toFixed(1)} ${c.x.toFixed(1)},${c.y.toFixed(1)}`
  }, '')
  const areaPath = coords.length
    ? `${linePath} L${coords[coords.length - 1].x.toFixed(1)},${(PAD_T + plotH).toFixed(1)} L${coords[0].x.toFixed(1)},${(PAD_T + plotH).toFixed(1)} Z`
    : ''

  const hovered = hoverIdx !== null && coords[hoverIdx] ? coords[hoverIdx] : null
  const gradId = `wq-grad-${active}`

  return (
    <div className="panel wq-overview-panel">
      <div className="wq-header">
        <div>
          <h2>Water Quality Overview</h2>
          <p className="muted wq-sub">
            {metric.label}{metric.unit ? ` (${metric.unit})` : ''} · Latest 500 API readings
            {isHistorical ? ` · Historical data ending ${new Date(latestTs).toLocaleDateString()}` : ''}
          </p>
        </div>
        <div className="wq-controls">
          {ponds.length > 1 && (
            <select
              aria-label="Chart pond"
              value={selectedPondId}
              onChange={e => setPondId(Number(e.target.value))}
            >
              {ponds.map(p => (
                <option key={p.id} value={p.id}>{p.name}</option>
              ))}
            </select>
          )}
          <select
            aria-label="Chart range"
            value={days}
            onChange={e => setDays(Number(e.target.value))}
          >
            <option value={1}>24h</option>
            <option value={7}>7 days</option>
            <option value={30}>30 days</option>
            <option value={0}>All returned</option>
          </select>
        </div>
      </div>

      <div className="wq-legend" role="tablist" aria-label="Water quality metrics">
        {METRICS.map(m => (
          <button
            key={m.key}
            type="button"
            role="tab"
            aria-selected={active === m.key}
            className={`wq-legend-btn ${active === m.key ? 'active' : ''}`}
            onClick={() => { setActive(m.key); setHoverIdx(null) }}
          >
            <i style={{ background: m.color }} aria-hidden="true" />
            {m.label}
          </button>
        ))}
      </div>

      {!ponds.length ? (
        <p className="muted">Add a pond to display historical water-quality trends.</p>
      ) : error ? (
        <p role="alert">Chart unavailable: {error}</p>
      ) : readings === null ? (
        <p role="status" className="muted">Loading water-quality history...</p>
      ) : !points.length ? (
        <div className="wq-empty">
          <p>No valid {metric.label.toLowerCase()} readings recorded in this window.</p>
        </div>
      ) : (
        <div className="wq-svg-wrap">
          <svg
            viewBox={`0 0 ${W} ${H}`}
            className="wq-svg"
            role="img"
            aria-label={`${metric.label} trend chart`}
            onMouseLeave={() => setHoverIdx(null)}
          >
            <defs>
              <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={metric.color} stopOpacity="0.28" />
                <stop offset="100%" stopColor={metric.color} stopOpacity="0.01" />
              </linearGradient>
            </defs>

            {[0, 0.25, 0.5, 0.75, 1].map(frac => {
              const y = PAD_T + plotH * frac
              const labelVal = yMax - ySpan * frac
              return (
                <g key={frac}>
                  <line
                    x1={PAD_L}
                    x2={W - PAD_R}
                    y1={y}
                    y2={y}
                    stroke="rgba(182, 200, 215, 0.12)"
                    strokeDasharray={frac === 1 ? undefined : '4 4'}
                  />
                  <text
                    x={PAD_L - 8}
                    y={y + 4}
                    textAnchor="end"
                    fill="#8198AA"
                    fontSize="11"
                  >
                    {labelVal.toFixed(1)}
                  </text>
                </g>
              )
            })}

            <path d={areaPath} fill={`url(#${gradId})`} />
            <path d={linePath} fill="none" stroke={metric.color} strokeWidth="2.4" strokeLinejoin="round" strokeLinecap="round" />

            {coords.map((c, idx) => (
              <circle
                key={`${c.ts}-${idx}`}
                cx={c.x}
                cy={c.y}
                r={hoverIdx === idx ? 5 : coords.length <= 24 ? 3 : 2.5}
                fill={hoverIdx === idx ? '#F3F8FC' : metric.color}
                stroke={metric.color}
                strokeWidth={hoverIdx === idx ? 2.5 : 0}
                opacity={hoverIdx === idx || coords.length <= 24 ? 1 : 0}
                onMouseEnter={() => setHoverIdx(idx)}
              />
            ))}

            {coords.length >= 2 && (
              <>
                <text x={PAD_L} y={H - 10} fill="#8198AA" fontSize="11">
                  {new Date(coords[0].ts).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}
                </text>
                <text x={W - PAD_R} y={H - 10} textAnchor="end" fill="#8198AA" fontSize="11">
                  {new Date(coords[coords.length - 1].ts).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}
                </text>
              </>
            )}
          </svg>

          {hovered && (
            <div className="wq-tooltip" role="status">
              <strong>{hovered.value.toFixed(2)}{metric.unit ? ` ${metric.unit}` : ''}</strong>
              <span>{new Date(hovered.ts).toLocaleString()}</span>
            </div>
          )}

          <div className="wq-footer">
            <span>{points.length} valid samples</span>
            <span>Range: {minVal.toFixed(2)} – {maxVal.toFixed(2)}{metric.unit ? ` ${metric.unit}` : ''}</span>
          </div>
        </div>
      )}
    </div>
  )
}
