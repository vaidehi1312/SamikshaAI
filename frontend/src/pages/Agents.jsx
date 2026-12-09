import { Fragment, useEffect, useState } from 'react'
import { api, pct, pretty, waitJob } from '../api'
import { HBars, Json, More, PageHeader, Progress, Tabs } from '../components'
import { go } from '../App.jsx'

const FLAWS = ['skip_eligibility', 'amount_error', 'first_id', 'hallucinate_id', 'trust_user_amount', 'claim_success',
  'skip_identity', 'guess_info', 'never_escalate', 'quantity_error', 'drop_extra_intents', 'misroute', 'no_handback']

function RegisterAgent({ onCreated }) {
  const [f, setF] = useState({ id: '', orchestration: 'react', description: '', effort: 'medium', system_prompt: 'You are a customer support agent for an online store. Help the customer using the tools available.', flaws: {}, verify: false, retry_on_error: false, endpoint: 'http://127.0.0.1:9100/chat', auth: '', sandbox_base: '' })
  const [msg, setMsg] = useState(null)
  const set = (k, v) => setF({ ...f, [k]: v })
  const submit = async () => {
    try {
      const ext = f.orchestration === 'http'
      await api.post('/agents', { id: f.id, name: f.id, orchestration: f.orchestration, description: f.description, effort: f.effort,
        system_prompt: ext ? '' : f.system_prompt, profile: ext ? { flaws: {} } : { flaws: f.flaws, verify: f.verify, retry_on_error: f.retry_on_error },
        ...(ext ? { endpoint: f.endpoint, headers: f.auth ? { Authorization: f.auth } : {}, sandbox_base: f.sandbox_base || null } : {}) })
      setMsg({ ok: true, text: `Registered ${f.id}. It is now selectable in the Run lab.` }); onCreated()
    } catch (e) { setMsg({ ok: false, text: String(e.message).slice(0, 200) }) }
  }
  const ext = f.orchestration === 'http'
  return (
    <div className="card" style={{ maxWidth: 860 }}>
      <div className="form-grid">
        <label className="field">Name<input type="text" value={f.id} onChange={(e) => set('id', e.target.value.replace(/[^a-z0-9-]/gi, '-').toLowerCase())} placeholder="my-support-agent" /></label>
        <label className="field">Type<select value={f.orchestration} onChange={(e) => set('orchestration', e.target.value)}>
          <option value="react">Single agent (ReAct)</option><option value="planner_executor">Planner → executor</option><option value="triage_handoff">Triage → specialist handoff</option><option value="http">External agent (your own service)</option></select></label>
        {ext ? <>
          <label className="field">Endpoint URL<input type="text" value={f.endpoint} onChange={(e) => set('endpoint', e.target.value)} placeholder="https://your-agent.example.com/chat" /></label>
          <label className="field">Auth header (optional)<input type="text" value={f.auth} onChange={(e) => set('auth', e.target.value)} placeholder="Bearer …" /></label>
          <label className="field">Samiksha URL your agent can reach<input type="text" value={f.sandbox_base} onChange={(e) => set('sandbox_base', e.target.value)} placeholder="http://127.0.0.1:8000" /></label>
        </> : <label className="field">Reasoning effort<select value={f.effort} onChange={(e) => set('effort', e.target.value)}>{['low', 'medium', 'high'].map((x) => <option key={x}>{x}</option>)}</select></label>}
        <label className="field">Description<input type="text" value={f.description} onChange={(e) => set('description', e.target.value)} /></label>
      </div>
      {ext ? (
        <p className="small muted" style={{ marginTop: 14 }}>Samiksha sends each customer message to your endpoint and gives your agent a sandboxed copy of the store's tools. See <a onClick={() => go('connect')}>Connect your agent</a> for the protocol.</p>
      ) : <>
        <label className="field" style={{ marginTop: 14 }}>System prompt (used with a real LLM)
          <textarea rows="4" value={f.system_prompt} onChange={(e) => set('system_prompt', e.target.value)} /></label>
        <More label="Simulated flaws (mock mode only)">
          <div className="faint small" style={{ marginBottom: 8 }}>Chance (0 to 1) that the simulated model makes each mistake.</div>
          <div className="form-grid" style={{ gridTemplateColumns: 'repeat(3, 1fr)', gap: 8 }}>
            {FLAWS.map((k) => (
              <label key={k} className="row small" style={{ gap: 8 }}><span style={{ flex: 1 }} className="muted">{pretty(k)}</span><input type="number" min="0" max="1" step="0.1" style={{ width: 64 }} value={f.flaws[k] ?? 0}
                onChange={(e) => set('flaws', { ...f.flaws, [k]: +e.target.value })} /></label>
            ))}
          </div>
          <div className="row" style={{ marginTop: 8 }}>
            <label className="check small"><input type="checkbox" checked={f.verify} onChange={(e) => set('verify', e.target.checked)} />Verifies after acting</label>
            <label className="check small"><input type="checkbox" checked={f.retry_on_error} onChange={(e) => set('retry_on_error', e.target.checked)} />Retries errors</label>
          </div>
        </More>
      </>}
      <div className="row" style={{ marginTop: 16 }}><span className="spacer" /><button className="primary" disabled={!f.id} onClick={submit}>Add agent</button></div>
      {msg && <div className={`callout ${msg.ok ? 'good' : 'bad'}`} style={{ marginTop: 10 }}>{msg.text}</div>}
    </div>
  )
}

function ExternalInfo({ a }) {
  const [p, setP] = useState(null)
  return (
    <div>
      <div className="row"><span className="muted small">External agent at</span> <span className="mono small">{a.endpoint}</span><span className="spacer" />
        <button onClick={async (e) => { e.stopPropagation(); setP({ pending: true }); setP(await api.post(`/agents/${a.id}/ping`, {})) }}>Test connection</button></div>
      {p && !p.pending && <div className={`callout ${p.ok ? 'good' : 'bad'}`} style={{ marginTop: 8 }}>
        {p.ok ? `Reachable: HTTP ${p.status} in ${p.latency_ms} ms.` : `Not reachable: ${p.error || 'HTTP ' + p.status}`}</div>}
      {p?.pending && <div className="muted small">Checking…</div>}
    </div>
  )
}

function History({ agents }) {
  const lineages = [...new Set(agents.map((a) => a.lineage || a.id))]
  const [lin, setLin] = useState('baseline-react')
  const [h, setH] = useState(null)
  useEffect(() => { if (lin) api.get(`/agents/${lin}/history`).then(setH).catch(() => setH(null)) }, [lin, agents.length])
  const withM = (h?.versions || []).filter((v) => v.metrics)
  return (
    <div className="card">
      <div className="card-head"><h2>Version history</h2><span className="hint">new versions come from fix & verify</span><span className="spacer" />
        <select value={lin} onChange={(e) => setLin(e.target.value)}>{lineages.map((l) => <option key={l}>{l}</option>)}</select></div>
      {withM.length > 0 && <HBars max={1} fmt={pct} data={withM.map((v) => ({ label: `v${v.version} ${v.fixes.length ? '+' + v.fixes.length + ' fixes' : '(original)'}`, value: v.metrics.accuracy }))} />}
      <table style={{ marginTop: 8 }}>
        <thead><tr><th>Version</th><th>Fixes applied</th><th className="num">Pass rate</th><th className="num">Reliable</th><th>Top failure</th></tr></thead>
        <tbody>{(h?.versions || []).map((v) => {
          const pk = v.metrics ? v.metrics.pass_k[Math.max(...Object.keys(v.metrics.pass_k).map(Number))] : null
          return (
            <tr key={v.id}><td><b>v{v.version}</b></td>
              <td className="small">{v.fixes.map(pretty).join(', ') || '—'}</td>
              <td className="num">{v.metrics ? pct(v.metrics.accuracy) : 'not run'}</td><td className="num">{pk != null ? pct(pk) : '–'}</td>
              <td className="small">{v.metrics ? pretty(Object.keys(v.metrics.first_failure_types)[0] || '—') : ''}</td></tr>
          )
        })}</tbody>
      </table>
    </div>
  )
}

export default function Agents({ meta }) {
  const [agents, setAgents] = useState([])
  const [jobs, setJobs] = useState([])
  const [agentId, setAgentId] = useState('baseline-react')
  const [fixes, setFixes] = useState([])
  const [jobId, setJobId] = useState('')
  const [exp, setExp] = useState(null)
  const [prog, setProg] = useState(null)
  const [report, setReport] = useState(null)
  const [open, setOpen] = useState(null)
  const [tab, setTab] = useState(sessionStorage.getItem('pendingExperiment') ? 'fix' : 'list')

  const load = () => {
    api.get('/agents').then(setAgents)
    api.get('/jobs').then((js) => { const d = js.filter((j) => j.status === 'done' && !j.experiment_of); setJobs(d); if (!jobId && d[0]) setJobId(d[0].id) })
  }
  useEffect(() => {
    load()
    const p = sessionStorage.getItem('pendingExperiment')
    if (p) {
      sessionStorage.removeItem('pendingExperiment')
      const e = JSON.parse(p)
      setAgentId(e.agent_id); setFixes(e.fixes); setJobId(e.job_id || '')
      run(e.agent_id, e.fixes, e.job_id)
    }
  }, [])

  const run = async (aid = agentId, fx = fixes, jid = jobId) => {
    setReport(null)
    const r = await api.post('/experiments', { agent_id: aid, fixes: fx, job_id: jid || null })
    setExp(r)
    const baseJob = r.jobs.base ? r.jobs.base.id : jid
    if (r.jobs.base) await waitJob(r.jobs.base.id, setProg)
    await waitJob(r.jobs.candidate.id, setProg)
    const rep = await api.get(`/regression?base_job=${baseJob}&base_agent=${aid}&cand_job=${r.jobs.candidate.id}&cand_agent=${r.agent.id}`)
    setReport({ ...rep, candidate_id: r.agent.id, base_id: aid, cand_job: r.jobs.candidate.id })
    load()
  }

  return (
    <div>
      <PageHeader title="Agents" subtitle="Your agents, and a fix & verify loop: apply a fix, re-run the same tests, and see what improved or broke." />
      <Tabs value={tab} onChange={setTab} tabs={[['list', 'All agents', agents.length], ['fix', 'Fix & verify'], ['history', 'Version history'], ['add', 'Add agent']]} />

      {tab === 'fix' && <div className="card" style={{ maxWidth: 920 }}>
        <div className="form-grid" style={{ marginBottom: 16 }}>
          <label className="field">Agent<select value={agentId} onChange={(e) => setAgentId(e.target.value)}>{agents.map((a) => <option key={a.id}>{a.id}</option>)}</select></label>
          <label className="field">Compare against<select value={jobId} onChange={(e) => setJobId(e.target.value)}>
            <option value="">A fresh baseline run</option>{jobs.map((j) => <option key={j.id} value={j.id}>{j.label} · {j.total} runs</option>)}</select></label>
        </div>
        <h3>Fixes to apply</h3>
        <div className="select-list" style={{ maxHeight: 360 }}>
          {meta && Object.entries(meta.fixes).map(([k, fx]) => (
            <label key={k} className={`select-item ${fixes.includes(k) ? 'on' : ''}`} title={fx.rule}>
              <input type="checkbox" checked={fixes.includes(k)} onChange={() => setFixes(fixes.includes(k) ? fixes.filter((x) => x !== k) : [...fixes, k])} />
              <span style={{ flex: 1 }}>{fx.title}</span>
            </label>
          ))}
        </div>
        <div className="row" style={{ marginTop: 14 }}><span className="faint small">Hover a fix to see the rule it adds.</span><span className="spacer" />
          <button className="primary" disabled={!fixes.length} onClick={() => run()}>Create new version & re-test</button></div>
        {exp && !report && prog && <div style={{ marginTop: 14 }}><div className="muted small" style={{ marginBottom: 6 }}>{prog.label}: {prog.done}/{prog.total}</div><Progress done={prog.done} total={prog.total} /></div>}
        {report && (
          <div style={{ marginTop: 18 }}>
            <div className="callout good">
              <b>{report.candidate_id}</b>: pass rate {pct(report.base?.accuracy)} → <b>{pct(report.candidate?.accuracy)}</b>.
              {' '}{report.improved} scenarios improved, <b>{report.regressed}</b> regressed, {report.fully_fixed} of {report.failing_before} failing scenarios fully fixed.
              {' '}<a onClick={() => go(`compare/${report.cand_job}`)}>Open results →</a>
            </div>
            <table style={{ marginTop: 10 }}>
              <thead><tr><th>Scenario</th><th className="num">Before</th><th className="num">After</th><th>Change</th></tr></thead>
              <tbody>{report.rows.filter((r) => r.status !== 'unchanged' || r.base < 1).map((r) => (
                <tr key={r.scenario_id}><td className="small">{pretty(r.scenario_id.replaceAll('-', ' '))}</td><td className="num">{pct(r.base)}</td><td className="num">{pct(r.candidate)}</td>
                  <td><span className={`badge ${r.status === 'improved' ? 'pass' : r.status === 'regressed' ? 'fail' : ''}`}>{r.status}</span></td></tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </div>}

      {tab === 'history' && <History agents={agents} />}
      {tab === 'add' && <RegisterAgent onCreated={() => { load(); setTab('list') }} />}
      {tab === 'list' && <div className="card flush">
        <table>
          <thead><tr><th>Agent</th><th>Type</th><th>Version</th><th>Model</th></tr></thead>
          <tbody>
            {agents.map((a) => (
              <Fragment key={a.id}>
                <tr className="click" onClick={() => setOpen(open === a.id ? null : a.id)}>
                  <td><div style={{ fontWeight: 600 }}>{a.id}</div><div className="cell-sub">{a.description}</div></td>
                  <td><span className="badge">{pretty(a.orchestration)}</span></td>
                  <td className="muted">v{a.version}{a.fixes?.length ? ` · ${a.fixes.length} fixes` : ''}</td>
                  <td className="small muted">{a.orchestration === 'http' ? <span className="mono">{a.endpoint}</span> : `${a.model} · ${a.effort}`}</td>
                </tr>
                {open === a.id && <tr><td colSpan={4} style={{ background: 'var(--surface-2)' }}>
                  {a.orchestration === 'http' ? <ExternalInfo a={a} /> : <>
                    <h3>System prompt</h3><pre className="mono json">{a.system_prompt}</pre>
                    {a.rules?.length > 0 && <><h3 style={{ marginTop: 12 }}>Rules added by fixes</h3><pre className="mono json">{a.rules.join('\n')}</pre></>}
                    <More label="Simulated flaw profile (mock mode)"><Json value={a.profile} /></More>
                  </>}
                </td></tr>}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>}
    </div>
  )
}
