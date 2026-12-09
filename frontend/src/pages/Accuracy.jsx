import { useEffect, useState } from 'react'
import { api, pct, pretty } from '../api'
import { PageHeader, Stats } from '../components'
import { go } from '../App.jsx'

export default function Accuracy() {
  const [d, setD] = useState(null)
  useEffect(() => { api.get('/accuracy').then(setD) }, [])
  if (!d) return <div className="muted">Loading…</div>
  return (
    <div>
      <PageHeader title="Diagnosis accuracy" subtitle="In mock mode, flaws are planted on purpose and hidden from the diagnosis engine. This page scores whether it named the right first failure." />
      <Stats items={[
        { label: 'Planted flaws', value: d.seeded_failures },
        { label: 'Correctly diagnosed', value: d.caught, small: pct(d.accuracy) },
        { label: 'Missed', value: d.missed },
        { label: 'Clean runs, no false alarm', value: d.clean_runs_passed },
      ]} />
      <div className="grid g2">
        <div className="card">
          <div className="card-head"><h2>By flaw</h2></div>
          <table><thead><tr><th>Flaw</th><th className="num">Seeded</th><th className="num">Caught</th><th className="num">Rate</th></tr></thead>
            <tbody>{Object.entries(d.by_flaw).map(([k, v]) => (
              <tr key={k}><td>{pretty(k)}</td><td className="num">{v.n}</td><td className="num">{v.caught}</td><td className="num">{pct(v.caught / v.n)}</td></tr>
            ))}</tbody></table>
        </div>
        <div className="card">
          <div className="card-head"><h2>Misses</h2></div>
          {!d.misclassified.length && !d.unlabelled_failures.length && <div className="good-ink">None. Every planted flaw was diagnosed correctly.</div>}
          {d.misclassified.map((m) => <div key={m.run_id} className="small"><a onClick={() => go(`run/${m.run_id}`)}>{m.run_id}</a>: expected {m.expected.join('/')} got {m.got?.type}</div>)}
          {d.unlabelled_failures.map((m) => <div key={m.run_id} className="small"><a onClick={() => go(`run/${m.run_id}`)}>{m.run_id}</a>: {m.agent} on {m.scenario} failed with {pretty(m.type)} (no seeded flaw)</div>)}
        </div>
      </div>
    </div>
  )
}
