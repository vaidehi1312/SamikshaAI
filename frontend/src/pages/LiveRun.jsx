import { useEffect, useRef, useState } from 'react'
import { api, PACES, pretty, subscribe } from '../api'
import { PageHeader, PassBadge } from '../components'
import { EventRow } from '../timeline.jsx'
import { go } from '../App.jsx'

const STATE_LABEL = {
  thinking: (s) => `${s.agent} is thinking…`,
  calling_tool: (s) => `${s.agent} is calling ${s.detail}…`,
  waiting: () => 'Waiting for the customer…',
  rate_limited: (s) => `${s.detail}…`,
}

export default function LiveRun({ runArg, meta }) {
  const [agents, setAgents] = useState([])
  const [scen, setScen] = useState([])
  const [form, setForm] = useState({ agent_id: 'baseline-react', scenario_id: 'refund-damaged', pace: 'demo', provider: 'auto' })
  const [runId, setRunId] = useState(runArg || sessionStorage.getItem('lastLive') || null)
  const [start, setStart] = useState(null)
  const [events, setEvents] = useState([])
  const [st, setSt] = useState(null)
  const [reasoning, setReasoning] = useState('')
  const [orders, setOrders] = useState({})
  const [refunds, setRefunds] = useState(0)
  const [others, setOthers] = useState([])
  const [flash, setFlash] = useState({})
  const [done, setDone] = useState(null)
  const [error, setError] = useState(null)
  const [stopped, setStopped] = useState(false)
  const endRef = useRef(null)

  useEffect(() => {
    api.get('/agents').then(setAgents)
    api.get('/scenarios').then(setScen)
  }, [])
  useEffect(() => { if (runArg && runArg !== runId) setRunId(runArg) }, [runArg])

  useEffect(() => {
    if (!runId) return
    setStart(null); setEvents([]); setSt(null); setReasoning(''); setDone(null); setError(null); setStopped(false); setFlash({}); setOthers([])
    return subscribe('run', runId, (m) => {
      if (m.kind === 'start') {
        setStart(m)
        setOrders(JSON.parse(JSON.stringify(m.initial_state.orders)))
        setRefunds(Object.keys(m.initial_state.refunds).length)
      } else if (m.kind === 'event') {
        const e = m.event
        if (['run', 'agent_span'].includes(e.type)) return
        setEvents((xs) => [...xs, e])
        if (e.type === 'llm_call') setReasoning('')
        ;(e.state_diff || []).forEach((d) => {
          if (d.table === 'orders') {
            setOrders((o) => ({ ...o, [d.id]: { ...o[d.id], ...Object.fromEntries(Object.entries(d.changes).map(([k, [, b]]) => [k, b])) } }))
            setFlash((f) => ({ ...f, [d.id]: (f[d.id] || 0) + 1 }))
          }
          if (d.table === 'refunds' && d.op === 'insert') { setRefunds((n) => n + 1); setFlash((f) => ({ ...f, refunds: (f.refunds || 0) + 1 })) }
          if (!['orders', 'refunds'].includes(d.table)) setOthers((xs) => [...xs, { ...d, k: `${d.table}-${d.id}-${xs.length}` }])
        })
      } else if (m.kind === 'state') {
        setSt(m)
        if (m.status === 'thinking') setReasoning('')
      } else if (m.kind === 'delta') {
        if (m.channel === 'reasoning') setReasoning((r) => r + m.text)
      } else if (m.kind === 'done') {
        setDone(m.run); setSt(null)
      } else if (m.kind === 'stopped') {
        setStopped(true); setSt(null); setReasoning('')
      } else if (m.kind === 'error') {
        setError(m.error); setSt(null)
      } else if (m.kind === 'missing') {
        // Finished long ago or the server restarted: show the saved run instead of a blank page.
        api.get(`/runs/${runId}`).then((r) => {
          setStart({ agent_id: r.agent_id, scenario_name: r.scenario_name, provider: r.provider, initial_state: r.initial_state })
          setOrders(r.final_state.orders); setRefunds(Object.keys(r.final_state.refunds || {}).length)
          setEvents(r.events.filter((e) => !['run', 'agent_span'].includes(e.type)))
          setDone(r)
        }).catch(() => { sessionStorage.removeItem('lastLive'); setRunId(null) })
      }
    })
  }, [runId])
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }) }, [events.length, reasoning.length > 0])

  const launch = async () => {
    const r = await api.post('/live/runs', form)
    sessionStorage.setItem('lastLive', r.run_id)
    window.location.hash = `#/live/${r.run_id}`
    setRunId(r.run_id)
  }
  const stepCount = events.filter((e) => e.type !== 'llm_call').length
  const target = String(start?.target_order ?? '')
  const shownOrders = Object.entries(orders).filter(([oid, o]) => oid === target || flash[oid] || (start && JSON.stringify(start.initial_state.orders[oid]) !== JSON.stringify(o)))

  return (
    <div>
      <PageHeader title="Watch live" subtitle="Run one scenario and watch each step stream in. Database rows flash when they change." />
      <div className="card">
        <div className="row" style={{ alignItems: 'flex-end' }}>
          <label className="field">Agent <select value={form.agent_id} onChange={(e) => setForm({ ...form, agent_id: e.target.value })}>{agents.map((a) => <option key={a.id}>{a.id}</option>)}</select></label>
          <label className="field" style={{ flex: 1, minWidth: 240 }}>Scenario <select value={form.scenario_id} onChange={(e) => setForm({ ...form, scenario_id: e.target.value })}>
            {scen.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
          <label className="field">Model <select value={form.provider} onChange={(e) => setForm({ ...form, provider: e.target.value })}>
            <option value="auto">{meta?.has_api_key ? `Live: ${meta.model}` : 'Mock (no key set)'}</option><option value="mock">Mock (simulated)</option></select></label>
          {(form.provider === 'mock' || !meta?.has_api_key) && <label className="field">Speed <select value={form.pace} onChange={(e) => setForm({ ...form, pace: e.target.value })}>{PACES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>}
          <button className="primary" onClick={launch} disabled={!!runId && !done && !error && !stopped}>▶ Start</button>
          {runId && !done && !error && !stopped && <button className="danger" onClick={() => { setStopped(true); setSt(null); api.post(`/live/runs/${runId}/stop`).catch(() => {}) }}>■ Stop</button>}
        </div>
      </div>

      {runId && (
        <div className={`verdict ${done ? (done.passed ? 'good' : 'bad') : error ? 'infra' : ''}`} style={{ padding: '16px 20px' }}>
          <div className="statusbar">
            {!done && !error && !stopped && <span className="pulse" />}
            <div style={{ flex: 1, minWidth: 0 }}>
              <div className="row" style={{ gap: 10 }}>
                <b>{start ? start.scenario_name : 'Starting…'}</b>
                {start && <span className="faint small">{start.agent_id} · {start.provider} · step {stepCount}</span>}
                <span className="spacer" />
                {done && <><PassBadge passed={done.passed} /><button className="sm" onClick={() => go(`run/${done.id}`)}>Open diagnosis →</button></>}
              </div>
              <div className="state-line">
                {stopped ? 'Stopped. This run was not saved.' : error ? <span className="fail-text">{error}</span>
                  : done ? (done.passed ? 'All checks passed.' : <>First failure: <b className="bad-ink">{done.first_failure?.title}</b> at step {done.first_failure?.step}</>)
                  : st ? (STATE_LABEL[st.status] || ((s) => `${s.agent}: ${pretty(s.status)}`))(st) : 'Waiting for the agent…'}
              </div>
              {reasoning && !done && !stopped && <div className="thought live">{reasoning}<span className="caret">▌</span></div>}
            </div>
          </div>
        </div>
      )}

      {runId && (
        <div className="grid g-main-side" style={{ alignItems: 'start' }}>
          <div className="card">
            <div className="card-head"><h2>Timeline</h2></div>
            <div className="tl">
              {events.map((e, i) => <EventRow key={e.event_id} e={e} step={e.type === 'llm_call' ? '' : events.slice(0, i + 1).filter((x) => x.type !== 'llm_call').length} fresh={i === events.length - 1 && !done} />)}
              {!done && !error && !stopped && <div className="muted small" style={{ paddingLeft: 46 }}><span className="dots">Working</span></div>}
              <div ref={endRef} />
            </div>
          </div>
          <div className="card flush" style={{ position: 'sticky', top: 20 }}>
            <div className="card-head" style={{ padding: '20px 20px 0' }}><h2>Database</h2>{!done && !error && !stopped && <span className="badge proven">live</span>}</div>
            <table>
              <thead><tr><th>Order</th><th>Status</th><th className="num">Refunded</th></tr></thead>
              <tbody>
                {shownOrders.map(([oid, o]) => (
                  <tr key={`${oid}-${flash[oid] || 0}`} className={flash[oid] ? 'flash' : ''}>
                    <td><span className="mono">#{oid}</span><div className="cell-sub">{o.item}</div></td>
                    <td>{o.status}</td><td className="num">₹{o.refunded_amount}<div className="cell-sub">of ₹{o.total}</div></td>
                  </tr>
                ))}
                <tr key={`refunds-${flash.refunds || 0}`} className={flash.refunds ? 'flash' : ''}><td colSpan={2} className="muted">Refund records</td><td className="num">{refunds}</td></tr>
                {others.map((d) => (
                  <tr key={d.k} className="flash"><td colSpan={3} className="small"><span className="mono">{d.op === 'insert' ? '+ new' : '~'} {d.table} #{d.id}</span>
                    <div className="cell-sub mono">{Object.entries(d.changes).filter(([k]) => k !== 'id').slice(0, 4).map(([k, [a, b]]) => d.op === 'insert' ? `${k}=${b}` : `${k}: ${a} → ${b}`).join(', ')}</div></td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}
