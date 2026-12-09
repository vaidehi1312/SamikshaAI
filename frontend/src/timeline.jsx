import { ms } from './api'

const LABEL = {
  user_message: 'Customer', agent_message: 'Agent reply', tool_call: 'Tool call', handoff: 'Handoff',
  plan: 'Plan', final_response: 'Final response', fault: 'Injected fault', intervention: 'Intervention', llm_call: 'Model call',
}
const TONE = {
  user_message: 't-user', agent_message: 't-agent', final_response: 't-agent', tool_call: 't-tool',
  handoff: 't-handoff', plan: 't-plan', llm_call: 't-llm',
}

const show = (v) => (typeof v === 'string' ? v : JSON.stringify(v))

/** One-line, human summary of a tool result: the first few scalar fields. */
function summarize(result) {
  if (result == null) return '—'
  if (typeof result !== 'object') return String(result)
  if (result.error) return `error: ${result.error}`
  const parts = Object.entries(result).filter(([, v]) => v != null && typeof v !== 'object').slice(0, 4)
  const rest = Object.keys(result).length - parts.length
  return parts.map(([k, v]) => `${k}: ${v}`).join(' · ') + (rest > 0 ? ` · +${rest} more` : '')
}

export function Diff({ diff }) {
  if (!diff || !diff.length) return null
  return (
    <div className="diff mono">
      {diff.map((d, i) => (
        <div key={i} className={d.op === 'insert' ? 'ins' : 'upd'}>
          {d.op === 'insert' ? '+ new' : '~'} {d.table} #{d.id}{'  '}
          {Object.entries(d.changes).filter(([k]) => d.op !== 'insert' || k !== 'id').slice(0, d.op === 'insert' ? 4 : 99)
            .map(([k, [a, b]]) => (d.op === 'insert' ? `${k}=${b}` : `${k}: ${a} → ${b}`)).join(', ')}
        </div>
      ))}
    </div>
  )
}

export function EventRow({ e, step, findings = [], ff, fresh }) {
  const isFirst = ff && ff.event_id === e.event_id
  const isFF = (f) => isFirst && f.type === ff.type
  const conseq = !isFirst && findings.some((f) => f.attributable)
  const a = e.attributes || {}
  const tone = TONE[e.type] || ''
  const lat = e.type === 'tool_call' ? a.simulated_latency_ms ?? a.latency_ms : e.type === 'llm_call' ? a.latency_ms : null

  return (
    <div className={`ev ${tone} ${isFirst ? 'first' : ''} ${conseq ? 'conseq' : ''} ${fresh ? 'fresh' : ''}`}>
      <div className="marker">{isFirst ? '!' : e.type === 'llm_call' ? '·' : step || ''}</div>
      <div className="content">
        <div className="content-box">
          <div className="head">
            <span className="kind">{e.type === 'fault' && e.name === 'agent_crash' ? 'Run error' : LABEL[e.type] || e.type}</span>
            {e.agent && e.type !== 'user_message' && <span className="who">{e.agent}</span>}
            {e.status === 'error' && <span className="badge fail">error</span>}
            {a.fault && <span className="badge env">fault: {a.fault.mode.replace('_', ' ')}</span>}
            {a.original_args && <span className="badge inferred">args rewritten</span>}
            {lat != null && <span className="when">{ms(lat)}</span>}
          </div>
          <div className="body">
            {e.type === 'user_message' && <div className="bubble user">{a.text}</div>}
            {(e.type === 'agent_message' || e.type === 'final_response') && <div className="bubble agent">{a.text || <i className="muted">(empty)</i>}</div>}
            {e.type === 'tool_call' && <>
              <div className="call"><span className="fn">{e.name}</span>(
                {Object.entries(a.args || {}).map(([k, v], i) => <span key={k}>{i > 0 && ', '}<span className="arg">{k}=</span>{show(v)}</span>)})</div>
              <div className="result-line">→ {summarize(a.result)}</div>
              <Diff diff={e.state_diff} />
            </>}
            {e.type === 'handoff' && <div className="small muted">{a.from_agent} → <b>{a.to_agent}</b>{a.payload?.summary ? `: ${a.payload.summary}` : ''}</div>}
            {e.type === 'plan' && <div className="small muted">
              {a.plan?.intent && <b>{a.plan.intent}: </b>}
              {(a.plan?.steps || (Array.isArray(a.plan) ? a.plan : [])).map((p) => (typeof p === 'string' ? p : p.tool || JSON.stringify(p))).join(' → ') || JSON.stringify(a.plan)}
            </div>}
            {(e.type === 'fault' || e.type === 'intervention') && <div className="small muted">{a.detail}</div>}
            {e.type === 'llm_call' && <>
              {a.reasoning && <div className="thought">{a.reasoning}</div>}
              <div className="small faint">
                {a.tool_calls?.length ? `requested ${a.tool_calls.map((c) => c.name).join(', ')}` : a.text ? `“${a.text.slice(0, 140)}”` : ''}
                {a.input_tokens != null && ` · ${a.input_tokens + (a.output_tokens || 0)} tokens`}
              </div>
            </>}
            {findings.map((f, i) => (
              <div key={i} className="finding">
                <span className={`badge ${!f.attributable ? 'env' : isFF(f) ? 'fail' : 'warn'}`}>
                  {!f.attributable ? 'Environment' : isFF(f) ? 'First failure' : f.consequence ? 'Consequence' : 'Issue'}
                </span>
                <span><b>{f.title}.</b> <span className="muted">{f.message}</span></span>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}
