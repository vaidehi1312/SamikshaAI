import { useEffect, useMemo, useState } from 'react'
import { api, ms, pretty, usd } from '../api'
import { Json, More, PageHeader, PassBadge, Tabs } from '../components'
import { go } from '../App.jsx'
import { EventRow } from '../timeline.jsx'

const LAYERS = [['tool', 'Tool use'], ['workflow', 'Workflow & policy'], ['outcome', 'Outcome']]

function Lineage({ rec }) {
  const lin = rec.lineage || []
  return (
    <div className="chain">
      <div className={`node ${['fabricated', 'stale', 'mismatch'].includes(rec.verdict) ? 'bad' : 'ok'}`}>
        <b>{rec.arg} = {String(rec.value)}</b> <span className="faint">in {rec.tool}, step {rec.step}</span>
        {rec.expected != null && <div className="faint small">expected {String(rec.expected)}</div>}
      </div>
      <span className="arrow">← from</span>
      {lin.length === 0 && <div className="node bad">nowhere in the conversation (made up)</div>}
      {lin.slice(0, 2).map((l, i) => (
        <div key={i} className={`node ${l.superseded || l.upstream?.superseded ? 'bad' : ''}`}>
          <b>{l.source === 'tool_result' ? `${l.agent} result` : l.source}</b>{l.step ? ` · step ${l.step}` : ''} · <span className="mono">{l.field}</span>
          {l.superseded && <div className="bad-ink small">later corrected by the customer</div>}
          {l.upstream?.superseded && <div className="bad-ink small">carried a superseded value</div>}
          {l.excerpt && <div className="faint small ellipsis" style={{ maxWidth: 380 }}>“{l.excerpt}”</div>}
        </div>
      ))}
    </div>
  )
}

function Verdict({ run, d, ff, onReplay, busy, replay }) {
  const layerChips = (
    <div className="check-chips">
      {LAYERS.map(([k, label]) => (
        <span key={k} className="chip">{d.layers?.[k] ? <span className="ok">✓</span> : <span className="no">✕</span>}{label}</span>
      ))}
    </div>
  )
  if (!ff) {
    return (
      <div className="verdict good">
        <div className="verdict-title"><span className="verdict-icon" style={{ background: 'var(--good)' }}>✓</span>Passed every check</div>
        <p className="verdict-msg muted">The agent followed policy, used grounded values, left the database in the expected state, and told the customer the truth.</p>
        <div style={{ marginTop: 14 }}>{layerChips}</div>
      </div>
    )
  }
  if (d.infrastructure_error) {
    return (
      <div className="verdict infra">
        <div className="verdict-title"><span className="verdict-icon" style={{ background: 'var(--warning)' }}>!</span>Run aborted before the agent finished</div>
        <p className="verdict-msg">{d.root_cause?.inferred || ff.message}</p>
        <More label="Raw error"><pre className="mono json">{ff.message}</pre></More>
      </div>
    )
  }
  const applyFix = (fix) => {
    sessionStorage.setItem('pendingExperiment', JSON.stringify({ agent_id: run.agent_id, fixes: [fix], job_id: run.job_id }))
    go('agents')
  }
  const ev = ff.evidence || {}
  return (
    <div className="verdict bad">
      <div className="verdict-title">
        <span className="verdict-icon" style={{ background: 'var(--critical)' }}>✕</span>
        {ff.title}
        <span className="badge">step {ff.step}</span>
        <span className="badge outline">{pretty(ff.category)}</span>
      </div>
      <p className="verdict-msg">{ff.message}</p>

      <div className="verdict-cols">
        <div>
          <h3>Likely cause</h3>
          <p style={{ margin: 0 }}>{d.root_cause?.inferred || d.root_cause?.proven}</p>
          <div className="faint small" style={{ marginTop: 6 }}>
            {d.root_cause?.inferred_by === 'llm_judge' ? 'Explained by an LLM judge' : 'Explained by heuristics'}{ff.component ? ` · component: ${ff.component}` : ''}
          </div>
          <div style={{ marginTop: 14 }}>{layerChips}</div>
        </div>
        <div>
          {d.recommendations?.length > 0 && <>
            <h3>Suggested fix</h3>
            {d.recommendations.slice(0, 2).map((r) => (
              <div key={r.fix_id} className="fix">
                <div style={{ flex: 1, fontWeight: 500 }}>{r.title}</div>
                <button className="sm" onClick={() => applyFix(r.fix_id)}>Apply & re-test</button>
              </div>
            ))}
          </>}
          <div className="row" style={{ marginTop: 10 }}>
            <button className="sm" disabled={busy || !!run.replay_of} onClick={onReplay}
              title="Re-run from the failing step with the mistake corrected, to prove it caused the failure">
              {busy ? 'Replaying…' : 'Prove it: replay with the step corrected'}
            </button>
          </div>
          {replay && (
            <div className={`callout ${replay.verdict === 'confirmed' ? 'good' : replay.verdict === 'not_confirmed' ? 'bad' : ''} small`} style={{ marginTop: 10 }}>
              {replay.status !== 'ok' ? replay.message : <>
                <b>{replay.verdict === 'confirmed' ? 'Cause confirmed.' : replay.verdict === 'not_confirmed' ? 'Not confirmed.' : pretty(replay.verdict)}</b> {replay.message}{' '}
                <a onClick={() => go(`run/${replay.replay_run_id}`)}>Open replay →</a>
              </>}
            </div>
          )}
        </div>
      </div>

      <More label="Show evidence">
        {(ev.expected != null || ev.allowed != null) && (
          <div className="kv" style={{ marginBottom: 12 }}>
            <div>Expected</div><div className="mono">{String(ev.expected ?? ev.allowed)}</div>
            <div>Actual</div><div className="mono">{String(ev.value ?? ev.amount)}</div>
          </div>
        )}
        {d.provenance.filter((p) => p.event_id === ff.event_id).map((p, i) => <Lineage key={i} rec={p} />)}
        {d.secondary_types?.length > 0 && (
          <div className="row small" style={{ marginTop: 10 }}><span className="faint">Knock-on failures:</span>{d.secondary_types.map((t) => <span key={t} className="badge warn">{pretty(t)}</span>)}</div>
        )}
      </More>
    </div>
  )
}

export default function RunDetail({ id }) {
  const [run, setRun] = useState(null)
  const [tab, setTab] = useState('timeline')
  const [showLLM, setShowLLM] = useState(false)
  const [replay, setReplay] = useState(null)
  const [busy, setBusy] = useState(false)
  const [play, setPlay] = useState(null) // number of timeline events revealed during playback
  useEffect(() => { setRun(null); setReplay(null); setPlay(null); setTab('timeline'); api.get(`/runs/${id}`).then(setRun) }, [id])
  useEffect(() => {
    if (play == null || !run) return
    const total = run.events.filter((e) => e.type !== 'run' && e.type !== 'agent_span' && (showLLM || e.type !== 'llm_call')).length
    if (play >= total) { const t = setTimeout(() => setPlay(null), 1500); return () => clearTimeout(t) }
    const t = setTimeout(() => {
      setPlay(play + 1)
      const el = document.getElementById('tl-end'); el && el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }, 650)
    return () => clearTimeout(t)
  }, [play, run, showLLM])

  const findingsByEvent = useMemo(() => {
    const m = {}
    ;(run?.diagnosis?.findings || []).forEach((f) => { if (f.event_id) (m[f.event_id] = m[f.event_id] || []).push(f) })
    return m
  }, [run])
  if (!run) return <div className="muted">Loading…</div>
  const d = run.diagnosis
  const ff = d.first_failure
  const stepOf = {}
  let n = 0
  run.events.forEach((e) => { if (!['run', 'llm_call', 'agent_span'].includes(e.type)) stepOf[e.event_id] = ++n })
  const allEvents = run.events.filter((e) => e.type !== 'run' && e.type !== 'agent_span' && (showLLM || e.type !== 'llm_call'))
  const events = play == null ? allEvents : allEvents.slice(0, play)

  // DB state as of the last revealed event (live during playback)
  const liveOrders = JSON.parse(JSON.stringify(run.initial_state.orders))
  events.forEach((e) => (e.state_diff || []).forEach((x) => {
    if (x.table === 'orders' && liveOrders[x.id]) Object.entries(x.changes).forEach(([k, [, b]]) => { liveOrders[x.id][k] = b })
  }))
  const shownFinal = play == null ? run.final_state.orders : liveOrders
  const targetId = run.scenario.constraints.expected_outcome?.order_id
  const touched = new Set(targetId != null ? [String(targetId)] : [])
  const otherChanges = []
  run.events.forEach((e) => (e.state_diff || []).forEach((x) => {
    if (x.table === 'orders') touched.add(String(x.id))
    else otherChanges.push(x)
  }))
  ;(d.outcome.goals || []).forEach((g) => g.order_id && run.initial_state.orders[g.order_id] && touched.add(String(g.order_id)))

  const doReplay = async () => { setBusy(true); try { setReplay(await api.post(`/runs/${run.id}/replay`)) } finally { setBusy(false) } }
  const model = run.provider === 'mock' ? 'mock' : run.model || run.provider

  return (
    <div>
      <PageHeader title={run.scenario_name} badge={<PassBadge passed={run.passed} />}
        back={['Results', () => (run.job_id ? go(`compare/${run.job_id}`) : window.history.back())]}
        subtitle={<>{run.agent_id} · {model} · trial {run.trial + 1} · {ms(run.metrics.latency_ms)} · {usd(run.metrics.cost_usd)}
          {run.replay_of && <> · replay of <a onClick={() => go(`run/${run.replay_of}`)}>original run</a></>}</>} />

      <Verdict run={run} d={d} ff={ff} onReplay={doReplay} busy={busy} replay={replay} />

      <Tabs value={tab} onChange={setTab} tabs={[
        ['timeline', 'Timeline', n],
        ['state', 'Database'],
        ['trace', 'Value trace', d.provenance.length],
        ['scenario', 'Test definition'],
        run.ground_truth?.length > 0 && ['truth', 'Seeded flaw'],
      ]} />

      {tab === 'timeline' && (
        <div className="card" style={{ maxWidth: 920 }}>
          <div className="card-head">
            <h2>What happened</h2><span className="spacer" />
            <label className="check small" style={{ padding: 0 }}><input type="checkbox" checked={showLLM} onChange={(e) => setShowLLM(e.target.checked)} /> Show model calls</label>
            <button className="sm" onClick={() => setPlay(play == null ? 1 : null)}>{play == null ? '▶ Replay' : '■ Stop'}</button>
          </div>
          <div className="tl">
            {events.map((e) => <EventRow key={e.event_id} e={e} step={stepOf[e.event_id]} findings={findingsByEvent[e.event_id] || []} ff={ff} fresh={play != null} />)}
            <div id="tl-end" />
            {play != null && play < allEvents.length && <div className="muted small" style={{ paddingLeft: 46 }}><span className="dots">Agent working</span></div>}
          </div>
        </div>
      )}

      {tab === 'state' && (
        <div className="grid g2" style={{ alignItems: 'start' }}>
          <div className="card flush">
            <div className="card-head" style={{ padding: '20px 20px 0' }}><h2>Orders</h2>{play != null && <span className="badge warn">at step {play}</span>}<span className="hint">before → after</span></div>
            <table>
              <thead><tr><th>Order</th><th>Status</th><th className="num">Refunded</th><th className="num">Total</th></tr></thead>
              <tbody>
                {[...touched].map((oid) => {
                  const b = run.initial_state.orders[oid] || {}, f = shownFinal[oid] || {}
                  const chg = (k) => b[k] !== f[k]
                  return (
                    <tr key={oid}>
                      <td><span className="mono">#{oid}</span><div className="cell-sub">{b.item}</div></td>
                      <td>{b.status}{chg('status') && <span className="warn-ink"> → {f.status}</span>}</td>
                      <td className="num">₹{b.refunded_amount}{chg('refunded_amount') && <span className="warn-ink"> → ₹{f.refunded_amount}</span>}</td>
                      <td className="num">₹{b.total}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            {otherChanges.length > 0 && <div style={{ padding: '0 20px 16px' }}><h3 style={{ marginTop: 12 }}>Other records changed</h3>
              {otherChanges.map((x, i) => <div key={i} className="small mono muted">{x.op === 'insert' ? '+' : '~'} {x.table} #{x.id}</div>)}</div>}
          </div>
          <div className="card">
            <div className="card-head"><h2>Checks</h2></div>
            {d.outcome.goals && <>
              <h3>Customer requests</h3>
              {d.outcome.goals.map((g, i) => (
                <div key={i} className="row small" style={{ marginBottom: 6, gap: 8 }}>
                  {g.ok ? <span className="good-ink">✓</span> : <span className="bad-ink">✕</span>}
                  <span>{pretty(g.intent)}{g.order_id ? ` · #${g.order_id}` : ''}</span>
                  {g.kind !== 'action' && <span className="badge">{g.kind}</span>}
                  {g.missing_mentions?.length > 0 && <span className="faint">reply didn't mention {g.missing_mentions.join(', ')}</span>}
                </div>
              ))}
              <div style={{ height: 10 }} />
            </>}
            <h3>Final database state</h3>
            {(d.outcome.final_state_checks || []).map((c, i) => (
              <div key={i} className="row small" style={{ marginBottom: 6, gap: 8 }}>
                {c.ok ? <span className="good-ink">✓</span> : <span className="bad-ink">✕</span>}
                <span>{c.where
                  ? <>{c.exists === false ? 'No new' : 'New'} {c.table} row where {Object.entries(c.where).map(([k, v]) => `${k}=${v}`).join(', ')}</>
                  : <>{c.table} #{c.id} {c.field} is <b>{String(c.actual)}</b>{!c.ok && <span className="faint"> (expected {String(c.equals)})</span>}</>}</span>
              </div>
            ))}
            {!d.outcome.final_state_checks?.length && <div className="small muted">Nothing should change: the database must stay untouched.</div>}
          </div>
        </div>
      )}

      {tab === 'trace' && (
        <div className="card flush">
          <div className="card-head" style={{ padding: '20px 20px 0' }}><h2>Where each value came from</h2><span className="hint">every tool argument, traced to its source</span></div>
          <table>
            <thead><tr><th>Step</th><th>Argument</th><th>Value</th><th>Source</th><th>Verdict</th></tr></thead>
            <tbody>
              {d.provenance.map((p, i) => (
                <tr key={i}>
                  <td className="faint">{p.step}</td><td className="mono">{p.tool}.{p.arg}</td><td className="mono">{String(p.value)}</td>
                  <td className="small muted">{(p.lineage || []).slice(0, 2).map((l) => `${l.source === 'tool_result' ? l.agent : l.source} (step ${l.step ?? '–'})`).join(', ') || '—'}</td>
                  <td><span className={`badge ${['grounded', 'intervention'].includes(p.verdict) ? 'pass' : 'fail'}`}>{p.verdict}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {tab === 'scenario' && (
        <div className="card" style={{ maxWidth: 920 }}>
          <p>{run.scenario.description}</p>
          <div className="kv">
            <div>Customer says</div><div>“{run.scenario.user?.opening}”</div>
            {run.scenario.constraints.goals && <><div>Requests</div><div>{run.scenario.constraints.goals.map((g) => `${pretty(g.intent)}${g.order_id ? ` #${g.order_id}` : ''}`).join(', ')}</div></>}
            {run.scenario.constraints.required_before?.length > 0 && <><div>Must check first</div><div>{run.scenario.constraints.required_before.map((r) => `${r.requires} before ${r.tool}`).join(', ')}</div></>}
            {run.scenario.constraints.prohibited?.length > 0 && <><div>Not allowed</div><div>{run.scenario.constraints.prohibited.map((p) => p.tool + (p.unless ? ' (except the right order)' : '')).join(', ')}</div></>}
            {run.scenario.faults?.length > 0 && <><div>Injected faults</div><div>{run.scenario.faults.map((f) => `${f.tool} ${f.mode}`).join(', ')}</div></>}
          </div>
          <More label="Raw constraints (JSON)"><Json value={{ constraints: run.scenario.constraints, faults: run.scenario.faults }} /></More>
        </div>
      )}

      {tab === 'truth' && (
        <div className="card" style={{ maxWidth: 920 }}>
          <p className="muted">In mock mode the flaw is planted on purpose and hidden from the diagnosis engine. It is only used to score whether the diagnosis was right.</p>
          {run.diagnosis_check && <p>Diagnosis result: <span className={`badge ${run.diagnosis_check.correct ? 'pass' : 'fail'}`}>{run.diagnosis_check.label}</span></p>}
          {run.ground_truth.map((g, i) => <div key={i} className="kv" style={{ marginBottom: 10 }}><div>Flaw</div><div>{pretty(g.flaw)}</div><div>Detail</div><div>{g.detail}</div></div>)}
        </div>
      )}
    </div>
  )
}
