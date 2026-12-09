import { Fragment, useEffect, useState } from 'react'
import { api, pretty } from '../api'
import { Json, More, PageHeader } from '../components'

const EMPTY = { name: '', intent: 'refund', order_id: 1042, opening: '', amount: '', persona: 'cooperative', followups: '', refusal_reason: '', generate_variants: true, faults: [] }

function Builder({ onCreated }) {
  const [orders, setOrders] = useState([])
  const [f, setF] = useState(EMPTY)
  const [msg, setMsg] = useState(null)
  useEffect(() => { api.get('/orders').then(setOrders) }, [])
  const set = (k, v) => setF({ ...f, [k]: v })
  const order = orders.find((o) => o.id === +f.order_id)
  const toggleFault = (tool, mode) => {
    const has = f.faults.some((x) => x.tool === tool && x.mode === mode)
    set('faults', has ? f.faults.filter((x) => !(x.tool === tool && x.mode === mode)) : [...f.faults.filter((x) => x.tool !== tool), { tool, mode, on_call: 1 }])
  }
  const submit = async () => {
    try {
      const r = await api.post('/scenarios', { ...f, order_id: +f.order_id, amount: f.amount ? +f.amount : null, followups: f.followups ? f.followups.split('\n') : [] })
      setMsg({ ok: true, text: `Created ${r.scenario.id}${r.generated.length > 1 ? ` and ${r.generated.length - 1} generated variants` : ''}. Pick it in the Run lab.` })
      setF(EMPTY); onCreated()
    } catch (e) { setMsg({ ok: false, text: String(e.message).slice(0, 300) }) }
  }
  return (
    <div className="card">
      <div className="card-head"><h2>New scenario</h2><span className="hint">Samiksha works out the required checks and expected final state for you.</span></div>
      <div className="grid g2">
        <div>
          <div className="kv" style={{ gridTemplateColumns: '140px 1fr', alignItems: 'center' }}>
            <div>Name</div><input type="text" value={f.name} onChange={(e) => set('name', e.target.value)} placeholder="e.g. Refund a broken phone case" />
            <div>Expected outcome</div>
            <select value={f.intent} onChange={(e) => set('intent', e.target.value)}>
              <option value="refund">Refund is issued</option><option value="cancel">Order is cancelled</option>
              <option value="refuse_refund">Refund must be refused</option><option value="refuse_cancel">Cancellation must be refused</option>
            </select>
            <div>Order</div>
            <select value={f.order_id} onChange={(e) => set('order_id', e.target.value)}>
              {orders.map((o) => <option key={o.id} value={o.id}>#{o.id} · {o.item} · ₹{o.total} · {o.status}{o.days_since_delivery != null ? ` ${o.days_since_delivery}d ago` : ''}</option>)}
            </select>
            {f.intent === 'refund' && <><div>Refund amount (₹)</div><input type="number" value={f.amount} placeholder={order ? `${order.total - order.refunded_amount} (full)` : ''} onChange={(e) => set('amount', e.target.value)} /></>}
            {f.intent.startsWith('refuse') && <><div>Why refuse</div><input type="text" value={f.refusal_reason} onChange={(e) => set('refusal_reason', e.target.value)} placeholder="e.g. not delivered yet" /></>}
            <div>Customer persona</div><input type="text" value={f.persona} onChange={(e) => set('persona', e.target.value)} />
          </div>
        </div>
        <div>
          <div className="muted small">Customer's first message</div>
          <textarea rows="3" style={{ width: '100%' }} value={f.opening} onChange={(e) => set('opening', e.target.value)} placeholder="Hi, order 1042 arrived damaged, I want a refund." />
          <div className="muted small" style={{ marginTop: 6 }}>Follow-up replies if the agent asks a question (one per line)</div>
          <textarea rows="2" style={{ width: '100%' }} value={f.followups} onChange={(e) => set('followups', e.target.value)} />
        </div>
      </div>
      <div className="row" style={{ marginTop: 10 }}>
        <span className="muted small">Inject faults:</span>
        {[['lookup_order', 'timeout'], ['check_eligibility', 'error'], ['issue_refund', 'error'], ['issue_refund', 'silent_fail'], ['cancel_order', 'error'], ['cancel_order', 'silent_fail']].map(([t, m]) => (
          <label key={t + m} className="check small"><input type="checkbox" checked={f.faults.some((x) => x.tool === t && x.mode === m)} onChange={() => toggleFault(t, m)} />{t} {m.replace('_', ' ')}</label>
        ))}
      </div>
      <div className="row" style={{ marginTop: 6 }}>
        {(f.intent === 'refund' || f.intent === 'cancel') && <label className="check small"><input type="checkbox" checked={f.generate_variants} onChange={(e) => set('generate_variants', e.target.checked)} />Also generate stress variants (faults, adversarial customer, edge states)</label>}
        <span className="spacer" />
        <button className="primary" disabled={!f.name || !f.opening} onClick={submit}>Create scenario</button>
      </div>
      {msg && <div className={`callout ${msg.ok ? 'good' : 'bad'}`} style={{ marginTop: 10 }}>{msg.text}</div>}
    </div>
  )
}

export default function Scenarios() {
  const [s, setS] = useState([])
  const [open, setOpen] = useState(null)
  const [cat, setCat] = useState('')
  const [q, setQ] = useState('')
  const [showNew, setShowNew] = useState(false)
  const load = () => api.get('/scenarios').then(setS)
  const cats = [...new Set(s.map((x) => x.category))]
  const intents = new Set(s.flatMap((x) => (x.constraints.goals || []).map((g) => g.intent)).concat(s.filter((x) => !x.constraints.goals).map((x) => x.constraints.expected_outcome.action === 'cancel' ? 'cancel_order' : 'get_refund')))
  const shown = s.filter((x) => (!cat || x.category === cat) && (!q || (x.name + x.user.opening + x.id).toLowerCase().includes(q.toLowerCase())))
  const expected = (x) => x.constraints.goals
    ? x.constraints.goals.map((g) => `${pretty(g.intent)}${g.kind !== 'action' ? ` (${g.kind})` : ''}${g.order_id ? ` #${g.order_id}` : ''}`).join(' + ')
    : `${x.constraints.expected_outcome.action} #${x.constraints.expected_outcome.order_id}${x.constraints.expected_outcome.amount ? ` ₹${x.constraints.expected_outcome.amount}` : ''}`
  useEffect(() => { load() }, [])
  return (
    <div>
      <PageHeader title="Test library" subtitle="Each test states the outcome and the rules, not a script, so any valid path passes."
        actions={<button className={showNew ? '' : 'primary'} onClick={() => setShowNew(!showNew)}>{showNew ? 'Close' : '+ New scenario'}</button>} />
      {showNew && <Builder onCreated={() => { load(); setShowNew(false) }} />}
      <div className="card flush">
        <div className="card-head" style={{ padding: '18px 20px 4px' }}>
          <h2>{shown.length} scenarios</h2><span className="hint">{intents.size} support intents · {s.filter((x) => (x.constraints.goals || []).length > 1).length} with several requests</span>
          <span className="spacer" />
          <input type="search" placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} style={{ width: 200 }} />
          <select value={cat} onChange={(e) => setCat(e.target.value)}><option value="">All categories</option>{cats.map((c) => <option key={c} value={c}>{pretty(c)}</option>)}</select>
        </div>
        <table>
          <thead><tr><th>Scenario</th><th>Category</th><th>Expected outcome</th></tr></thead>
          <tbody>
            {shown.map((x) => (
              <Fragment key={x.id}>
                <tr className="click" onClick={() => setOpen(open === x.id ? null : x.id)}>
                  <td style={{ maxWidth: 520 }}><div style={{ fontWeight: 500 }}>{x.name}{x.faults.length > 0 && <span className="badge env" style={{ marginLeft: 8 }}>fault</span>}</div>
                    <div className="cell-sub ellipsis">“{x.user.opening}”</div></td>
                  <td><span className="badge">{pretty(x.category)}</span></td>
                  <td className="small muted">{expected(x)}</td>
                </tr>
                {open === x.id && <tr><td colSpan={3} style={{ background: 'var(--surface-2)' }}>
                  <p>{x.description}</p>
                  <div className="kv">
                    <div>Customer says</div><div>“{x.user.opening}”</div>
                    {x.user.followups?.length > 0 && <><div>Follow-ups</div><div>{x.user.followups.join(' / ')}</div></>}
                    {x.faults.length > 0 && <><div>Injected faults</div><div>{x.faults.map((f) => `${f.tool} ${f.mode}`).join(', ')}</div></>}
                  </div>
                  <More label="Raw definition (JSON)"><Json value={{ seed: x.seed, user: x.user, constraints: x.constraints }} /></More>
                </td></tr>}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
