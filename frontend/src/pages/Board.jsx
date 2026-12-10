import { useEffect, useMemo, useRef, useState } from 'react'
import { AGENT_COLORS, api, pct, pretty, subscribe } from '../api'
import { PageHeader, Progress, Stats } from '../components'
import { go } from '../App.jsx'

const STATE_TXT = { thinking: 'thinking', calling_tool: 'calling tool', running: 'starting', waiting_user: 'waiting on customer', rate_limited: 'rate-limited, retrying' }

function choose(n, k) {
  if (k > n) return 0
  let r = 1
  for (let i = 0; i < k; i++) r = (r * (n - i)) / (i + 1)
  return r
}

/** pass^k over scenarios whose trials have all finished (tau-bench estimator). */
function passK(tiles, trials) {
  const by = {}
  tiles.forEach((t) => { (by[t.scenario_id] = by[t.scenario_id] || []).push(t) })
  const complete = Object.values(by).filter((ts) => ts.length === trials && ts.every((t) => t.status === 'pass' || t.status === 'fail'))
  if (!complete.length) return null
  const out = {}
  for (let k = 1; k <= trials; k++) {
    out[k] = complete.reduce((s, ts) => s + choose(ts.filter((t) => t.status === 'pass').length, k) / choose(trials, k), 0) / complete.length
  }
  return { values: out, scenarios: complete.length, of: Object.keys(by).length }
}

function fromRun(r) {
  return { status: r.passed ? 'pass' : 'fail', run_id: r.id, ff: r.first_failure, check: r.diagnosis_check }
}

export default function Board({ jobId }) {
  const [stopping, setStopping] = useState(false)
  const [job, setJob] = useState(null)
  const [tiles, setTiles] = useState({}) // key -> tile
  const [feed, setFeed] = useState([])
  const [now, setNow] = useState(Date.now())
  const [lost, setLost] = useState(false)
  const order = useRef([])

  useEffect(() => {
    if (!jobId) return
    setTiles({}); setFeed([]); setJob(null); setLost(false)
    const fallback = async () => {
      // Server restarted or job is old: rebuild the board from stored runs.
      try {
        const [j, runs] = await Promise.all([api.get(`/jobs/${jobId}`), api.get(`/runs?job_id=${jobId}`)])
        setJob(j)
        const t = {}
        runs.forEach((r) => {
          const key = `${r.agent_id}|${r.scenario_id}|${r.trial}`
          t[key] = { key, agent_id: r.agent_id, scenario_id: r.scenario_id, scenario_name: r.scenario_name, trial: r.trial, ...fromRun(r) }
        })
        order.current = Object.keys(t)
        setTiles(t)
      } catch { setLost(true) }
    }
    const stop = subscribe('job', jobId, (m) => {
      if (m.kind === 'missing') { fallback(); return }
      if (m.kind === 'init') {
        setJob(m.job)
        const t = {}
        m.tasks.forEach((x) => { t[x.key] = { ...x, status: 'queued' } })
        order.current = m.tasks.map((x) => x.key)
        setTiles(t)
      } else if (m.kind === 'progress') {
        setTiles((prev) => prev[m.key] && !['pass', 'fail', 'error', 'stopped'].includes(prev[m.key].status)
          ? { ...prev, [m.key]: { ...prev[m.key], status: 'running', run_id: m.run_id, state: m.status, detail: m.detail } } : prev)
      } else if (m.kind === 'result') {
        setTiles((prev) => {
          const cur = prev[m.key]
          if (!cur) return prev
          const next = m.run ? { ...cur, ...fromRun(m.run) } : m.stopped ? { ...cur, status: 'stopped' } : { ...cur, status: 'error', error: m.error }
          return { ...prev, [m.key]: next }
        })
        if (m.run && !m.run.passed) setFeed((f) => [{ key: m.key, run: m.run }, ...f].slice(0, 40))
        if (!m.stopped) setJob((j) => j && { ...j, done: (j.done || 0) + 1 })
      } else if (m.kind === 'stopping') {
        setStopping(true)
      } else if (m.kind === 'job_done') {
        setJob(m.job)
        if (m.job.status === 'stopped') {
          setStopping(false)
          setTiles((prev) => Object.fromEntries(Object.entries(prev).map(([k, t]) =>
            [k, ['queued', 'running'].includes(t.status) ? { ...t, status: 'stopped' } : t])))
        }
        if (!order.current.length) fallback()
      }
    })
    return stop
  }, [jobId])

  const running = job?.status === 'running'
  const stopJob = async () => {
    if (!window.confirm('Stop this suite? Runs already finished are kept; the rest are skipped.')) return
    setStopping(true)
    try { await api.post(`/jobs/${jobId}/stop`) } catch { setStopping(false) }
  }
  useEffect(() => {
    if (!running) return
    const t = setInterval(() => setNow(Date.now()), 250)
    return () => clearInterval(t)
  }, [running])

  const list = order.current.map((k) => tiles[k]).filter(Boolean)
  const agents = useMemo(() => [...new Set(list.map((t) => t.agent_id))], [list.length]) // eslint-disable-line react-hooks/exhaustive-deps
  const count = (ts, s) => ts.filter((t) => t.status === s).length
  const totals = { done: count(list, 'pass') + count(list, 'fail') + count(list, 'error'), pass: count(list, 'pass'), fail: count(list, 'fail'), run: count(list, 'running') }
  const trials = job?.trials || 1
  const end = job?.finished ? job.finished * 1000 : now
  const elapsed = job?.created ? Math.max(0, (end - job.created * 1000) / 1000) : 0

  if (!jobId) return <div><PageHeader title="Suite board" /><div className="card"><div className="empty">Start a suite from <a onClick={() => go('lab')}>Run tests</a> to watch it here.</div></div></div>
  if (lost) return <div><PageHeader title="Suite board" /><div className="card">This suite is no longer available. <a onClick={() => go('overview')}>Back to overview</a></div></div>

  return (
    <div>
      <PageHeader title={job?.label || 'Suite'} badge={running ? <span className="badge proven"><span className="pulse" style={{ width: 7, height: 7 }} /> {stopping ? 'stopping…' : 'running'}</span> : job?.status === 'done' ? <span className="badge pass">Done</span> : job?.status === 'stopped' ? <span className="badge">Stopped</span> : null}
        back={['Run tests', () => go('lab')]}
        subtitle={job ? `${job.provider === 'mock' ? 'Simulated' : `Live ${job.provider}`} · ${trials} trial${trials > 1 ? 's' : ''} per scenario · ${elapsed.toFixed(0)} s` : 'Connecting…'}
        actions={running ? <button className="danger" onClick={stopJob} disabled={stopping}>{stopping ? 'Stopping…' : '■ Stop suite'}</button>
          : ['done', 'stopped'].includes(job?.status) && totals.done > 0 && <button className="primary" onClick={() => go(`compare/${jobId}`)}>See results →</button>} />

      <Stats items={[
        { label: 'Completed', value: totals.done, small: `/ ${list.length}` },
        { label: 'Running now', value: totals.run },
        { label: 'Passed', value: totals.pass, small: totals.done ? pct(totals.pass / totals.done) : '' },
        { label: 'Failed', value: totals.fail },
      ]} />
      <div style={{ margin: '-8px 0 20px' }}><Progress done={totals.done} total={list.length || 1} /></div>

      <div className="board">
        <div className="board-cols">
          {agents.map((a, i) => {
            const ts = list.filter((t) => t.agent_id === a)
            const done = count(ts, 'pass') + count(ts, 'fail') + count(ts, 'error')
            const pk = passK(ts, trials)
            const scen = [...new Set(ts.map((t) => t.scenario_id))]
            return (
              <div key={a} className="card board-col">
                <div className="row" style={{ gap: 8 }}><span className="swatch" style={{ background: AGENT_COLORS[i % AGENT_COLORS.length] }} /><h2>{a}</h2>
                  <span className="spacer" /><span className="faint small">{done}/{ts.length}</span></div>
                <div className="agent-rate">{done ? pct(count(ts, 'pass') / done) : '—'}</div>
                <div className="faint small">pass rate{trials > 1 && pk ? ` · all ${trials} trials pass: ${pct(pk.values[trials])}` : ''}</div>
                <div className="tiles">
                  {scen.map((sid) => {
                    const row = ts.filter((t) => t.scenario_id === sid).sort((x, y) => x.trial - y.trial)
                    return (
                      <div key={sid} className="tile-row" title={row[0].scenario_name}>
                        <div className="tile-name">{row[0].scenario_name}</div>
                        {row.map((t) => (
                          <div key={t.key} className={`btile ${t.status}`}
                            title={`${t.scenario_name} · trial ${t.trial + 1}\n${t.status === 'running' ? (STATE_TXT[t.state] || t.state || 'running') + (t.detail ? `: ${t.detail}` : '') : t.status}${t.ff ? `\nFirst failure: ${t.ff.title}` : ''}${t.error ? `\n${t.error}` : ''}`}
                            onClick={() => t.run_id && go(t.status === 'running' ? `live/${t.run_id}` : `run/${t.run_id}`)}>
                            {t.status === 'pass' ? '✓' : t.status === 'fail' ? '✕' : t.status === 'error' ? '!' : t.status === 'stopped' ? '–' : ''}
                          </div>
                        ))}
                      </div>
                    )
                  })}
                </div>
              </div>
            )
          })}
        </div>
        <div className="card board-feed">
          <div className="card-head" style={{ marginBottom: 4 }}><h2>Latest failures</h2></div>
          {!feed.length && <div className="muted small">{totals.done ? 'No failures yet.' : 'Waiting for the first result…'}</div>}
          {feed.map(({ key, run }) => (
            <div key={key} className="feed-row" onClick={() => go(`run/${run.id}`)}>
              <div className="small" style={{ fontWeight: 500 }}>{run.scenario_name}</div>
              <div className="small"><span className="fail-text">{run.first_failure ? run.first_failure.title : 'Failed'}</span> <span className="faint">· {run.agent_id}</span></div>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
