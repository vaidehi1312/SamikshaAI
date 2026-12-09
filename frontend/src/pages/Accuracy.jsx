import { useEffect, useState } from 'react'
import { api, pct, pretty } from '../api'
import { PageHeader, Stats } from '../components'
import { go } from '../App.jsx'

export default function Accuracy() {
  const [d, setD] = useState(null)
  const [jobs, setJobs] = useState([])
  const [jobId, setJobId] = useState('')
  useEffect(() => { api.get('/jobs').then((js) => setJobs(js.filter((j) => j.status === 'done' && j.provider === 'mock' && !j.experiment_of))) }, [])
  useEffect(() => { api.get(`/accuracy${jobId ? `?job_id=${jobId}` : ''}`).then((x) => { setD(x); if (!jobId && x.job_id) setJobId(x.job_id) }) }, [jobId])
  if (!d) return <div className="muted">Loading…</div>
  const header = <PageHeader title="Diagnosis accuracy"
    subtitle="Mock agents make planted mistakes that the diagnosis engine can't see. This page checks whether Samiksha named the right mistake."
    actions={jobs.length > 0 && <select value={jobId} onChange={(e) => setJobId(e.target.value)}>{jobs.map((j) => <option key={j.id} value={j.id}>{j.label} · {j.total} runs</option>)}</select>} />
  if (!d.job_id || !d.seeded_failures) return (
    <div>{header}
      <div className="card"><div className="empty"><h2>No mock suite to score yet</h2>
        <p>Only mock runs have planted mistakes to check against (live LLM runs don't). Run a suite with the model set to <b>Mock</b>, then come back.</p>
        <button className="primary" onClick={() => go('lab')}>Run tests</button></div></div>
    </div>
  )
  return (
    <div>
      {header}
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
