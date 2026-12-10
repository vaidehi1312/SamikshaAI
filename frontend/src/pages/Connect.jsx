import { useEffect, useState } from 'react'
import { api, pretty, WS } from '../api'
import { go } from '../App.jsx'
import { More, PageHeader } from '../components'

const Code = ({ children }) => <pre className="mono code">{children}</pre>

export default function Connect() {
  const [c, setC] = useState(null)
  useEffect(() => { api.get('/catalogue').then(setC) }, [])
  const base = c?.public_base || 'http://127.0.0.1:8000'
  return (
    <div>
      <PageHeader title="Connect your agent" subtitle="Test an agent running in your own backend, in any framework. Samiksha plays the customer, gives your agent a safe copy of the store, and diagnoses every run." />

      <div className="grid g3">
        <div className="card"><div className="step-num">1</div><h2 style={{ marginBottom: 6 }}>Agent connector</h2><p className="small muted">Samiksha POSTs each customer turn to your agent's chat endpoint and reads its reply. Register the endpoint on the <a onClick={() => go('agents')}>Agents page</a> as an <b>External HTTP agent</b>.</p></div>
        <div className="card"><div className="step-num">2</div><h2 style={{ marginBottom: 6 }}>Tool sandbox</h2><p className="small muted">During the run your agent calls the store tools Samiksha hands it, over plain HTTP or <b>MCP</b>, instead of your real order and payment APIs. Every call is logged with its DB diff, faults can be injected, and no real refund ever happens.</p></div>
        <div className="card"><div className="step-num">3</div><h2 style={{ marginBottom: 6 }}>Trace ingest (optional)</h2><p className="small muted">Send your internal steps (routing, plans, handoffs, LLM calls) as <b>OpenTelemetry</b> spans or Samiksha events. Diagnosis then names the exact sub-agent that failed instead of only the outcome.</p></div>
      </div>

      <div className="card">
        <div className="card-head"><h2>The protocol</h2></div>
        <div className="grid g2">
          <div><h3>Samiksha → your endpoint (one POST per customer turn)</h3>
            <Code>{`{
  "session_id": "a1b2c3d4e5",
  "turn": 1,
  "message": "Please cancel order 1061 and refund order 1042",
  "history": [],
  "sandbox": {
    "tools_url":  "${base}/api/sandbox/a1b2c3d4e5/tools",
    "mcp_url":    "${base}/api/sandbox/a1b2c3d4e5/mcp",
    "events_url": "${base}/api/ingest/a1b2c3d4e5/events",
    "otlp_url":   "${base}/api/ingest/a1b2c3d4e5/v1/traces",
    "token": "<per-run bearer token>"
  },
  "tools": [ ...tool schemas, first turn only ]
}`}</Code></div>
          <div><h3>Your endpoint → Samiksha</h3>
            <Code>{`{
  "reply": "Order 1061 is cancelled and your refund of ₹2000 is processed.",
  "events": [ optional native events, see below ],
  "input_tokens": 1830, "output_tokens": 212   // optional, for cost metrics
}`}</Code>
            <h3>Calling a tool (plain HTTP)</h3>
            <Code>{`POST {tools_url}/check_eligibility
Authorization: Bearer <token>
X-Samiksha-Agent: billing.worker      # optional: which of YOUR agents is calling
{"order_id": 1042, "action": "refund"}

→ {"result": {"eligible": true, "max_refund": 2000, ...}, "is_error": false}`}</Code>
          </div>
        </div>
      </div>

      <div className="grid g2">
        <div className="card"><h2>Tools over MCP</h2>
          <p className="small">The same sandbox speaks MCP (JSON-RPC 2.0 over HTTP, protocol {`2025-06-18`}). Point any MCP client at <span className="mono">mcp_url</span> with the bearer token.</p>
          <Code>{`POST {mcp_url}
{"jsonrpc":"2.0","id":1,"method":"tools/call",
 "params":{"name":"track_order","arguments":{"order_id":1073}}}

→ {"jsonrpc":"2.0","id":1,"result":{
     "content":[{"type":"text","text":"{\\"status\\":\\"shipped\\", ...}"}],
     "structuredContent":{...}, "isError":false}}`}</Code>
          <p className="small muted">Also supported: initialize, ping, tools/list, and batched requests.</p>
        </div>
        <div className="card"><h2>Trace ingest</h2>
          <p className="small"><b>OpenTelemetry:</b> export spans (OTLP/HTTP JSON) to <span className="mono">otlp_url</span>. Mapping: <span className="mono">gen_ai.operation.name</span> chat → LLM call, invoke_agent → agent span; <span className="mono">gen_ai.agent.name</span> → component. Set <span className="mono">samiksha.event_type=handoff</span> with <span className="mono">samiksha.handoff.to / .order_id / .summary</span> for handoffs. Tool spans are ignored because the sandbox already recorded them.</p>
          <p className="small"><b>Native:</b> return <span className="mono">events</span> in the reply, or POST them to <span className="mono">events_url</span>:</p>
          <Code>{`{"events": [
  {"type": "handoff", "agent": "router",
   "attributes": {"specialist": "refunds", "order_id": 1042,
                  "summary": "refund order 1042"}},
  {"type": "llm_call", "agent": "refunds",
   "attributes": {"model": "claude-opus-5-5", "reasoning": "..."}}
]}`}</Code>
        </div>
      </div>

      <div className="card">
        <h2>Try it with the example agent</h2>
        <p className="small">The repo ships a small two-component agent (router → worker) that uses the sandbox over HTTP or MCP and reports OpenTelemetry spans. It has two realistic bugs for Samiksha to find: it cancels without the eligibility check, and it drops the second request in multi-request messages.</p>
        <Code>{`# terminal 1: Samiksha                     # terminal 2: the example agent
./run.sh                                    python examples/external_agent/agent_server.py      # :9100
                                            TOOL_MODE=mcp python examples/external_agent/agent_server.py

# register it (or use the Agents page form)
curl -X POST '${base}/api/agents?ws=${WS}' -H 'content-type: application/json' \\
  -d '{"id":"shopbot","name":"shopbot","orchestration":"http","endpoint":"http://127.0.0.1:9100/chat"}'`}</Code>
        <p className="small">Then pick <b>shopbot</b> in the Run lab or the Live run page. If your agent runs on another machine, set <span className="mono">SAMIKSHA_PUBLIC_URL</span> (or the agent's "Samiksha URL") to an address it can reach.</p>
      </div>

      {c && <More label={`Supported intents (${c.intents.length}) and sandbox tools (${c.tools.length})`}><div className="grid g2">
        <div className="card"><h2>{c.intents.length} supported intents</h2>
          <table><thead><tr><th>Intent</th><th>Kind</th><th>Owner</th><th>Tool</th></tr></thead>
            <tbody>{c.intents.map((i) => <tr key={i.id}><td>{i.label}<div className="mono small muted">{i.category} · {i.id}</div></td><td><span className="badge">{i.kind}</span></td><td className="small">{pretty(i.specialist)}</td><td className="mono small">{i.tool || '—'}</td></tr>)}</tbody></table>
        </div>
        <div className="card"><h2>{c.tools.length} sandbox tools</h2>
          <table><thead><tr><th>Tool</th><th>What it does</th></tr></thead>
            <tbody>{c.tools.map((t) => <tr key={t.name}><td className="mono small">{t.name}</td><td className="small">{t.description}</td></tr>)}</tbody></table>
        </div>
      </div></More>}
    </div>
  )
}
