import { useEffect, useMemo, useState } from 'react'
import { PACES, api, pretty } from '../api'
import { PageHeader } from '../components'
import { go } from '../App.jsx'

const ORCH = { react: 'Single agent', planner_executor: 'Planner → executor', triage_handoff: 'Multi-agent handoff', http: 'External' }

export default function Lab({ meta }) {
  const jobArg = window.location.hash.split('/')[2]
  const [agents, setAgents] = useState([])
  const [scen, setScen] = useState([])
  const [selA, setSelA] = useState([])
  const [selS, setSelS] = useState([])
  const [trials, setTrials] = useState(3)
  const [provider, setProvider] = useState('auto')
  const [pace, setPace] = useState('fast')
  const [q, setQ] = useState('')
  const [busy, setBusy] = useState(false)
  const [running, setRunning] = useState([])
  useEffect(() => { api.get('/jobs').then((js) => setRunning(js.filter((j) => j.status === 'running'))).catch(() => {}) }, [])

  useEffect(() => { if (jobArg) go(`board/${jobArg}`) }, [jobArg])
  useEffect(() => {
    api.get('/agents').then((a) => { setAgents(a); setSelA(a.filter((x) => x.builtin).map((x) => x.id)) })
    api.get('/scenarios').then((s) => { setScen(s); setSelS(s.filter((x) => !x.variant).map((x) => x.id)) })
  }, [])

  const start = async () => {
    setBusy(true)
    const j = await api.post('/jobs', { agent_ids: selA, scenario_ids: selS, trials, provider, pace, label: 'Custom run' })
    sessionStorage.setItem('lastJob', j.id)
    go(`board/${j.id}`)
  }
  const groups = useMemo(() => {
    const g = {}
    scen.filter((s) => !q || (s.name + s.id + s.category).toLowerCase().includes(q.toLowerCase()))
      .forEach((s) => { (g[s.category] = g[s.category] || []).push(s) })
    return g
  }, [scen, q])
  const toggle = (list, set, id) => set(list.includes(id) ? list.filter((x) => x !== id) : [...list, id])
  const total = selA.length * selS.length * trials
  const live = provider === 'live' || (provider === 'auto' && meta?.has_api_key)

  return (
    <div>
      <PageHeader title="Run tests" subtitle="Choose agents and scenarios, then watch the results come in." />
      {running.map((j) => (
        <div key={j.id} className="callout row" style={{ marginBottom: 20 }}>
          <span className="pulse" style={{ width: 8, height: 8 }} />
          <span style={{ flex: 1 }}><b>{j.label}</b> is still running ({j.done}/{j.total}). It keeps going in the background while you use other pages.</span>
          <button className="sm" onClick={() => go(`board/${j.id}`)}>Watch it →</button>
        </div>
      ))}

      <div className="grid g-main-side" style={{ alignItems: 'start' }}>
        <div className="card">
          <div className="card-head"><h2>Scenarios</h2><span className="hint">{selS.length} of {scen.length} selected</span><span className="spacer" />
            <input type="search" placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} style={{ width: 180 }} />
          </div>
          <div className="row small" style={{ marginBottom: 10, gap: 14 }}>
            <a onClick={() => setSelS(scen.filter((s) => !s.variant).map((s) => s.id))}>Core only</a>
            <a onClick={() => setSelS(scen.map((s) => s.id))}>All, incl. stress variants</a>
            <a onClick={() => setSelS([])}>Clear</a>
          </div>
          <div className="select-list" style={{ maxHeight: 520 }}>
            {Object.entries(groups).map(([cat, ss]) => (
              <div key={cat}>
                <div className="group-label">{pretty(cat)}</div>
                {ss.map((s) => (
                  <label key={s.id} className={`select-item ${selS.includes(s.id) ? 'on' : ''}`}>
                    <input type="checkbox" checked={selS.includes(s.id)} onChange={() => toggle(selS, setSelS, s.id)} />
                    <span style={{ flex: 1 }}>{s.name}</span>
                    {s.variant && <span className="badge outline">stress</span>}
                  </label>
                ))}
              </div>
            ))}
          </div>
        </div>

        <div style={{ position: 'sticky', top: 20 }}>
          <div className="card">
            <div className="card-head"><h2>Agents</h2></div>
            <div className="select-list">
              {agents.map((a) => (
                <label key={a.id} className={`select-item ${selA.includes(a.id) ? 'on' : ''}`} title={a.description}>
                  <input type="checkbox" checked={selA.includes(a.id)} onChange={() => toggle(selA, setSelA, a.id)} />
                  <span style={{ flex: 1, fontWeight: 500 }}>{a.id}</span>
                  <span className="faint small">{ORCH[a.orchestration] || pretty(a.orchestration)}</span>
                </label>
              ))}
            </div>
          </div>

          <div className="card">
            <div className="card-head"><h2>Settings</h2></div>
            <div className="stack">
              <label className="field">Model
                <select value={provider} onChange={(e) => setProvider(e.target.value)}>
                  <option value="auto">Automatic{meta?.has_api_key ? ` (live ${meta.provider})` : ' (mock)'}</option>
                  <option value="mock">Mock (simulated, free)</option>
                  <option value="live" disabled={!meta?.has_api_key}>{meta?.has_api_key ? `Live: ${meta.model}` : 'Live LLM (no API key set)'}</option>
                </select></label>
              <div className="row" style={{ alignItems: 'flex-end' }}>
                <label className="field" style={{ width: 110 }}>Trials each
                  <input type="number" min="1" max="10" value={trials} onChange={(e) => setTrials(Math.max(1, +e.target.value))} /></label>
                {!live && <label className="field" style={{ flex: 1 }}>Playback speed
                  <select value={pace} onChange={(e) => setPace(e.target.value)}>{PACES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>}
              </div>
            </div>
            <hr className="sep" />
            <div className="row">
              <div><div style={{ fontSize: 22, fontWeight: 700 }}>{total}</div><div className="faint small">runs</div></div>
              <span className="spacer" />
              <button className="primary" disabled={!total || busy} onClick={start}>{busy ? 'Starting…' : 'Start'}</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
