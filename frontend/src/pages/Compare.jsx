import { useEffect, useState } from 'react'
import { AGENT_COLORS, api, label, ms, pct, pretty, usd } from '../api'
import { Empty, More, PageHeader, PassKChart, Seg } from '../components'
import { go } from '../App.jsx'

/** Cell colour for a 0..1 pass rate: red → amber → green, kept soft so text stays readable. */
const heat = (r) => r == null ? 'transparent'
  : `color-mix(in srgb, ${r >= 0.9 ? 'var(--good)' : r >= 0.5 ? 'var(--warning)' : 'var(--critical)'} ${r >= 0.9 ? 16 : 22}%, transparent)`

export default function Compare({ jobArg }) {
  const [jobs, setJobs] = useState([])
  const [jobId, setJobId] = useState(jobArg || '')
  const [data, setData] = useState(null)
  const [only, setOnly] = useState('fail')
  const [all, setAll] = useState(false)
  useEffect(() => { api.get('/jobs').then((js) => setJobs(js.filter((j) => ['done', 'stopped'].includes(j.status)))) }, [])
  useEffect(() => { api.get(`/compare${jobId ? `?job_id=${jobId}` : ''}`).then((d) => { setData(d); if (!jobId && d.job_id) setJobId(d.job_id) }) }, [jobId])
  if (!data) return <div className="muted">Loading…</div>
  const agents = Object.entries(data.agents)
  const color = Object.fromEntries(agents.map(([a], i) => [a, AGENT_COLORS[i % 4]]))
  const maxK = Math.max(1, ...agents.map(([, m]) => Math.max(...Object.keys(m.pass_k).map(Number))))
  const cats = [...new Set(agents.flatMap(([, m]) => Object.keys(m.by_category)))]
  const rows = Object.entries(data.matrix).filter(([, row]) => only === 'all' || agents.some(([a]) => row[a] && row[a].passed < row[a].n))

  return (
    <div>
      <PageHeader title="Results" subtitle="Every agent on the same scenarios, seeds and checks."
        actions={jobs.length > 0 && <select value={jobId} onChange={(e) => setJobId(e.target.value)} style={{ maxWidth: 320 }}>
          {jobs.map((j) => <option key={j.id} value={j.id}>{j.label} · {j.total} runs</option>)}
        </select>} />
      {!agents.length && <div className="card"><Empty title="No finished suite yet"><a onClick={() => go('lab')}>Run tests</a> first.</Empty></div>}
      {agents.length > 0 && <>
        <div className="card flush">
          <table>
            <thead><tr><th>Agent</th><th className="num">Pass rate</th><th className="num" title={`Chance that all ${maxK} trials of a scenario pass`}>Reliable ({maxK}/{maxK})</th><th className="num">Avg latency</th><th className="num">Avg cost</th><th className="num">Flaky scenarios</th></tr></thead>
            <tbody>
              {agents.map(([a, m]) => (
                <tr key={a}>
                  <td style={{ fontWeight: 500 }}><span className="swatch" style={{ background: color[a] }} />{a}</td>
                  <td className="num" style={{ fontWeight: 700, fontSize: 15 }}>{pct(m.accuracy)}</td>
                  <td className="num">{pct(m.pass_k[maxK])}</td>
                  <td className="num muted">{ms(m.avg_latency_ms)}</td><td className="num muted">{usd(m.avg_cost_usd)}</td>
                  <td className="num muted">{m.flaky_scenarios.length}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {agents.some(([, m]) => m.estimated) && <div className="faint small" style={{ padding: '0 20px 14px' }}>Latency and cost are estimates in mock mode.</div>}
        </div>

        <div className="grid g2">
          <div className="card">
            <div className="card-head"><h2>Reliability over repeated trials</h2></div>
            <div className="faint small" style={{ marginTop: -8, marginBottom: 10 }}>pass^k: chance that k runs in a row all succeed</div>
            <PassKChart series={agents.map(([a, m]) => ({ name: a, color: color[a], points: m.pass_k }))} />
          </div>
          <div className="card">
            <div className="card-head"><h2>Top failure reasons</h2></div>
            <div className="stack" style={{ gap: 14 }}>
              {agents.map(([a, m]) => {
                const top = Object.entries(m.first_failure_types).sort((x, y) => y[1] - x[1]).slice(0, 3)
                return (
                  <div key={a}>
                    <div className="small" style={{ fontWeight: 600, marginBottom: 4 }}><span className="swatch" style={{ background: color[a] }} />{a}</div>
                    {top.length ? top.map(([k, v]) => <div key={k} className="row small" style={{ gap: 8, paddingLeft: 16 }}><span className="muted" style={{ flex: 1 }}>{label(k)}</span><span className="num faint">{v}</span></div>)
                      : <div className="small good-ink" style={{ paddingLeft: 16 }}>No failures</div>}
                  </div>
                )
              })}
            </div>
          </div>
        </div>

        <div className="card">
          <div className="card-head"><h2>Pass rate by category</h2></div>
          <div style={{ overflowX: 'auto' }}>
            <table className="heat-table">
              <thead><tr><th /> {agents.map(([a]) => <th key={a} className="tiny">{a}</th>)}</tr></thead>
              <tbody>
                {cats.map((cat) => (
                  <tr key={cat}>
                    <td className="lbl">{label(cat)}</td>
                    {agents.map(([a, m]) => {
                      const v = m.by_category[cat]
                      return <td key={a}><div className="heat" style={{ background: heat(v) }}>{v == null ? '–' : `${Math.round(v * 100)}%`}</div></td>
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="card">
          <div className="card-head"><h2>Scenarios</h2><span className="hint">passed trials per agent · click to open a run</span><span className="spacer" />
            <Seg value={only} onChange={setOnly} options={[['fail', `With failures (${Object.values(data.matrix).filter((row) => agents.some(([a]) => row[a] && row[a].passed < row[a].n)).length})`], ['all', `All (${Object.keys(data.matrix).length})`]]} />
          </div>
          <div style={{ overflowX: 'auto' }}>
            <table className="heat-table">
              <thead><tr><th /> {agents.map(([a]) => <th key={a} className="tiny">{a}</th>)}</tr></thead>
              <tbody>
                {(all ? rows : rows.slice(0, 15)).map(([sid, row]) => (
                  <tr key={sid}>
                    <td className="lbl">{label(sid.replaceAll('-', ' ').replace('+', ' · '))}</td>
                    {agents.map(([a]) => {
                      const c = row[a]
                      if (!c) return <td key={a} />
                      const rate = c.passed / c.n
                      return (
                        <td key={a}>
                          <div className="heat" style={{ background: heat(rate), cursor: 'pointer' }} onClick={() => go(`run/${c.fail_id || c.run_ids[0]}`)}
                            title={c.top_failure ? pretty(c.top_failure) : 'All trials passed'}>
                            {c.passed}/{c.n}
                          </div>
                        </td>
                      )
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {rows.length > 15 && <button className="sm ghost" style={{ marginTop: 8 }} onClick={() => setAll(!all)}>{all ? 'Show fewer' : `Show all ${rows.length}`}</button>}
          <More label="More metrics (tokens, tool calls, p95 latency)">
            <table>
              <thead><tr><th>Agent</th><th className="num">Runs</th><th className="num">pass^1</th><th className="num">p95 latency</th><th className="num">Avg tokens</th><th className="num">Avg tool calls</th></tr></thead>
              <tbody>{agents.map(([a, m]) => (
                <tr key={a}><td>{a}</td><td className="num">{m.runs}</td><td className="num">{pct(m.pass_k[1])}</td><td className="num">{ms(m.p95_latency_ms)}</td><td className="num">{m.avg_tokens}</td><td className="num">{m.avg_tool_calls}</td></tr>
              ))}</tbody>
            </table>
          </More>
        </div>
      </>}
    </div>
  )
}
