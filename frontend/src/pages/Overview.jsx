import { useEffect, useState } from 'react'
import { api, label, ms, pct, pretty, usd } from '../api'
import { Empty, HBars, PageHeader, Stats } from '../components'
import { go } from '../App.jsx'

export default function Overview() {
  const [o, setO] = useState(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { api.get('/overview').then(setO) }, [])

  const quickstart = async () => {
    setBusy(true)
    const [agents, scen] = await Promise.all([api.get('/agents'), api.get('/scenarios')])
    const job = await api.post('/jobs', { agent_ids: agents.filter((a) => a.builtin).map((a) => a.id), scenario_ids: scen.map((s) => s.id), trials: 3, pace: 'fast', label: 'Full suite' })
    sessionStorage.setItem('lastJob', job.id)
    go(`board/${job.id}`)
  }

  if (!o) return <div className="muted">Loading…</div>
  const types = Object.entries(o.failure_types).sort((a, b) => b[1] - a[1])
  return (
    <div>
      <PageHeader title="Overview" subtitle="Find out where your agent failed, why, and how to fix it."
        actions={<><button onClick={() => go('lab')}>Custom run</button><button className="primary" disabled={busy} onClick={quickstart}>{busy ? 'Starting…' : 'Run full suite'}</button></>} />

      {o.runs === 0 ? (
        <div className="card">
          <Empty title="No runs yet">
            <p>Run all four built-in agents against every scenario ({o.scenarios}), three times each, and watch the results come in.</p>
            <button className="primary" disabled={busy} onClick={quickstart}>{busy ? 'Starting…' : 'Run full suite'}</button>
          </Empty>
        </div>
      ) : <>
        <Stats items={[
          { label: 'Runs', value: o.runs, hint: `${o.agents} agents · ${o.scenarios} scenarios` },
          { label: 'Pass rate', value: pct(o.success_rate), hint: `${o.runs - o.passed} failed runs` },
          { label: 'Avg latency', value: ms(o.avg_latency_ms), hint: 'per run' },
          { label: 'Total cost', value: usd(o.total_cost_usd), hint: 'estimated' },
        ]} />

        <div className="grid g2">
          <div className="card">
            <div className="card-head"><h2>Why runs fail</h2><span className="hint">first failure in each run</span></div>
            <HBars color="var(--critical)" data={types.slice(0, 7).map(([k, v]) => ({ label: label(k), value: v }))} />
            {types.length > 7 && <div className="faint small" style={{ marginTop: 8 }}>+ {types.length - 7} less common reasons</div>}
          </div>
          <div className="card flush">
            <div className="card-head" style={{ padding: '20px 20px 0' }}><h2>Recent suites</h2></div>
            <table>
              <tbody>
                {o.jobs.slice(0, 6).map((j) => (
                  <tr key={j.id} className="click" onClick={() => go(j.status !== 'running' ? `compare/${j.id}` : `board/${j.id}`)}>
                    <td><div style={{ fontWeight: 500 }}>{j.label}</div><div className="cell-sub">{j.provider === 'mock' ? 'Simulated' : `Live · ${j.provider}`} · {j.total} runs</div></td>
                    <td className="num" style={{ width: 120 }}>
                      {j.status === 'done' ? <span className="badge pass">Done</span> : j.status === 'running' ? <span className="badge proven">{j.done}/{j.total}</span> : <span className="badge">{j.status}</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="card flush">
          <div className="card-head" style={{ padding: '20px 20px 0' }}><h2>Latest failures</h2><span className="spacer" /><a className="small" onClick={() => go('compare')}>All results →</a></div>
          <table>
            <thead><tr><th>Scenario</th><th>Agent</th><th>What went wrong</th></tr></thead>
            <tbody>
              {o.recent_failures.slice(0, 8).map((r) => (
                <tr key={r.id} className="click" onClick={() => go(`run/${r.id}`)}>
                  <td style={{ fontWeight: 500 }}>{r.scenario_name}</td>
                  <td className="muted">{r.agent_id}</td>
                  <td><span className="bad-ink">{r.first_failure?.title || 'Failed'}</span>{r.first_failure?.step != null && <span className="faint small"> · step {r.first_failure.step}</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </>}
    </div>
  )
}
