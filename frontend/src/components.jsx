import { useState } from 'react'
import { AGENT_COLORS, pretty } from './api'

export function PassBadge({ passed }) {
  return passed ? <span className="badge pass">✓ Passed</span> : <span className="badge fail">✕ Failed</span>
}

export function PageHeader({ title, subtitle, back, badge, actions }) {
  return (
    <div className="page-head">
      <div className="titles">
        {back && <a className="back" onClick={back[1]}>← {back[0]}</a>}
        <div className="title-row"><h1>{title}</h1>{badge}</div>
        {subtitle && <div className="subtitle">{subtitle}</div>}
      </div>
      {actions && <div className="row">{actions}</div>}
    </div>
  )
}

export function Tabs({ tabs, value, onChange }) {
  return (
    <div className="tabs">
      {tabs.filter(Boolean).map(([k, label, count]) => (
        <button key={k} className={value === k ? 'on' : ''} onClick={() => onChange(k)}>{label}{count != null && <span className="count">{count}</span>}</button>
      ))}
    </div>
  )
}

export function Seg({ options, value, onChange }) {
  return (
    <div className="seg">
      {options.map(([k, label]) => <button key={k} className={value === k ? 'on' : ''} onClick={() => onChange(k)}>{label}</button>)}
    </div>
  )
}

export function Stats({ items }) {
  return (
    <div className="stats">
      {items.map((it) => (
        <div className="stat" key={it.label}>
          <div className="label">{it.label}</div>
          <div className="value">{it.value}{it.small && <small>{it.small}</small>}</div>
          {it.hint && <div className="hint">{it.hint}</div>}
        </div>
      ))}
    </div>
  )
}

export function More({ label = 'Show details', children, open }) {
  return <details className="more" open={open}><summary>{label}</summary><div className="more-body">{children}</div></details>
}

export function Empty({ title, children }) {
  return <div className="empty">{title && <h2>{title}</h2>}<div>{children}</div></div>
}

export function Tile({ label, value, hint }) {
  return (
    <div className="card tile">
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      {hint && <div className="hint">{hint}</div>}
    </div>
  )
}

export function Progress({ done, total }) {
  return <div className="progress"><div style={{ width: `${total ? (100 * done) / total : 0}%` }} /></div>
}

/** Horizontal bars for counts/rates. One series, so no legend; value labels in text ink. */
export function HBars({ data, max, color = 'var(--series-1)', fmt = (v) => v, onClick }) {
  const m = max ?? Math.max(1, ...data.map((d) => d.value))
  return (
    <div>
      {data.map((d) => (
        <div className="hbar" key={d.label} title={`${d.label}: ${fmt(d.value)}`} onClick={() => onClick && onClick(d)}
          style={{ cursor: onClick ? 'pointer' : 'default' }}>
          <div className="ellipsis">{d.label}</div>
          <div className="track"><div className="fill" style={{ width: `${(100 * d.value) / m}%`, background: d.color || color }} /></div>
          <div className="num muted">{fmt(d.value)}</div>
        </div>
      ))}
      {!data.length && <div className="muted small">No data yet.</div>}
    </div>
  )
}

/** pass^k line chart: one line per agent, crosshair tooltip, legend + end labels. */
export function PassKChart({ series }) {
  const [hover, setHover] = useState(null)
  const W = 520, H = 220, P = { l: 40, r: 110, t: 12, b: 28 }
  const ks = [...new Set(series.flatMap((s) => Object.keys(s.points).map(Number)))].sort((a, b) => a - b)
  if (!ks.length) return <div className="muted small">Run at least 2 trials per scenario to see pass^k.</div>
  const x = (k) => P.l + (ks.length === 1 ? 0 : ((k - ks[0]) / (ks[ks.length - 1] - ks[0])) * (W - P.l - P.r))
  const y = (v) => P.t + (1 - v) * (H - P.t - P.b)
  return (
    <div style={{ position: 'relative' }}>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" onMouseLeave={() => setHover(null)}
        onMouseMove={(e) => {
          const r = e.currentTarget.getBoundingClientRect()
          const px = ((e.clientX - r.left) / r.width) * W
          const k = ks.reduce((b, k2) => (Math.abs(x(k2) - px) < Math.abs(x(b) - px) ? k2 : b), ks[0])
          setHover({ k, cx: e.clientX, cy: e.clientY })
        }}>
        {[0, 0.25, 0.5, 0.75, 1].map((v) => (
          <g key={v}>
            <line x1={P.l} x2={W - P.r} y1={y(v)} y2={y(v)} stroke="var(--border)" />
            <text x={P.l - 6} y={y(v) + 4} fill="var(--text-muted)" fontSize="10" textAnchor="end">{v * 100}%</text>
          </g>
        ))}
        {ks.map((k) => <text key={k} x={x(k)} y={H - 8} fill="var(--text-muted)" fontSize="10" textAnchor="middle">k={k}</text>)}
        {hover && <line x1={x(hover.k)} x2={x(hover.k)} y1={P.t} y2={H - P.b} stroke="var(--text-muted)" strokeDasharray="3 3" />}
        {(() => {
          // nudge end labels apart so they never collide
          const ends = series.map((s, i) => {
            const kk = ks.filter((k) => s.points[k] != null)
            return { i, y: kk.length ? y(s.points[kk[kk.length - 1]]) : 0 }
          }).sort((a, b) => a.y - b.y)
          for (let j = 1; j < ends.length; j++) if (ends[j].y - ends[j - 1].y < 13) ends[j].y = ends[j - 1].y + 13
          series.forEach((s, i) => { s._ly = ends.find((e) => e.i === i).y })
          return null
        })()}
        {series.map((s, i) => {
          // Series with the same value at a k would hide each other: fan them out by 4 px so every line shows.
          const nudge = (k) => {
            const same = series.map((o, j) => [j, o.points[k]]).filter(([, v]) => v != null && Math.abs(v - s.points[k]) < 0.005).map(([j]) => j)
            return same.length > 1 ? (same.indexOf(i) - (same.length - 1) / 2) * 4 : 0
          }
          const pts = ks.filter((k) => s.points[k] != null).map((k) => [x(k), y(s.points[k]) + nudge(k)])
          const last = pts[pts.length - 1]
          return (
            <g key={s.name}>
              <polyline points={pts.map((p) => p.join(',')).join(' ')} fill="none" stroke={s.color || AGENT_COLORS[i % 4]} strokeWidth="2" />
              {pts.map((p, j) => <circle key={j} cx={p[0]} cy={p[1]} r="4" fill={s.color || AGENT_COLORS[i % 4]} stroke="var(--surface-1)" strokeWidth="2" />)}
              {last && <text x={last[0] + 8} y={s._ly + 4} fill="var(--text-secondary)" fontSize="11">{s.name}</text>}
            </g>
          )
        })}
      </svg>
      {hover && (
        <div className="tooltip" style={{ left: hover.cx + 12, top: hover.cy + 12 }}>
          <div><b>pass^{hover.k}</b></div>
          {series.map((s, i) => (
            <div key={s.name}><span className="swatch" style={{ background: s.color || AGENT_COLORS[i % 4] }} />{s.name}: {s.points[hover.k] != null ? `${(s.points[hover.k] * 100).toFixed(1)}%` : '–'}</div>
          ))}
        </div>
      )}
      <div className="legend">{series.map((s, i) => <span key={s.name}><span className="swatch" style={{ background: s.color || AGENT_COLORS[i % 4] }} />{s.name}</span>)}</div>
    </div>
  )
}

export function Json({ value }) {
  return <pre className="mono json">{JSON.stringify(value, null, 2)}</pre>
}

export function TypeBadge({ type, category }) {
  return <span className="badge" title={pretty(category)}>{pretty(type)}</span>
}
