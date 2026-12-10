# Samiksha AI

**AI agent testing, observability & debugging platform.**
Don't just find out that your AI agent failed. Find out exactly *where*, *why*, and *how to fix it*, then prove the fix works.

Samiksha runs AI customer-support agents against a simulated e-commerce backend, checks what actually changed in the database instead of trusting what the agent says, and diagnoses the first observable failure with evidence.

## Quick start

Windows: double-click or run `run.bat`. macOS/Linux: `./run.sh`. Both read keys from `.env` in the repo root.

```bash
./run.sh            # builds the dashboard, starts API + UI on http://localhost:8000
```

Or run the two halves separately:

```bash
cd backend && pip install -r requirements.txt && uvicorn samiksha.main:app --reload --port 8000
cd frontend && npm install && npm run dev      # http://localhost:5173 (proxies /api to :8000)
```

Open the dashboard and click **Run the full suite** (4 agents × 21 scenarios × 3 trials = 252 runs, about one second in mock mode).

Headless: `cd backend && python -m samiksha.cli --trials 3` prints the comparison table and diagnosis accuracy. Tests: `cd backend && pytest -q`.

### LLM provider

* **No key (default): mock mode.** A deterministic simulated model drives every agent. Each agent profile carries *seeded flaws* (e.g. skip the eligibility check 50% of the time), sampled per trial from a fixed seed, so runs vary across trials (that is what pass^k measures) yet are fully reproducible. Latency and cost are simulated and labelled as such.
* **Live mode:** copy `.env.example` to `.env` and set one key. The agents, the simulated customer and the LLM judge then use that provider:

| Key | Provider | Default model |
|---|---|---|
| `GROQ_API_KEY` | Groq (OpenAI-compatible, has a free tier) | `openai/gpt-oss-120b` |
| `XAI_API_KEY` | xAI Grok (OpenAI-compatible) | `grok-4.7` |
| `GEMINI_API_KEY` | Google Gemini (OpenAI-compatible, has a free tier) | `gemini-3.5-flash` |
| `ANTHROPIC_API_KEY` | Anthropic Claude | `claude-opus-5-5` |
| `OPENAI_API_KEY` + `SAMIKSHA_BASE_URL` | any OpenAI-compatible endpoint | `gpt-4o-mini` |

`SAMIKSHA_PROVIDER` forces a provider (or `mock`), and `SAMIKSHA_MODEL` overrides the model. When several keys are set, the order is Groq, xAI, Gemini, Anthropic, OpenAI. Free tiers rate-limit, so live jobs run 2 at a time (1 on Gemini) and retry on HTTP 429. Gemini runs with `reasoning_effort=low` for speed; set `SAMIKSHA_REASONING_EFFORT` to change it. In the Run lab, pick **auto** (live if a key is set) or **mock** per job.

## E-commerce coverage: 30 intents, multi-intent conversations
The sandbox store and its 24 tools cover the common support intents, based on the Bitext customer-support intent taxonomy (ORDER, REFUND, SHIPPING_ADDRESS, DELIVERY, PAYMENT, INVOICE, CANCELLATION_FEE, ACCOUNT, NEWSLETTER, FEEDBACK, CONTACT), the return/exchange/coupon operations of tau-bench retail, and eDesk's 2026 ticket mix (post-sales 29%, order status 19%, returns 8%, cancellations 7%).

* **Intent kinds:** *action* (mutates the store after the required policy check), *info* (answer from a read tool; the reply must quote the facts), *escalate* (must go to a human team via `transfer_to_human`), *unsupported* (say so and point to the website).
* **71 scenarios:** every intent, refusals (out-of-window return, out-of-stock exchange, address change after shipping, expired coupon), identity verification for account changes, and 7 multi-intent conversations (e.g. "cancel 1061 and refund 1042", three requests across three specialists, one refused and one done).
* **Multi-agent:** the triage agent routes to five specialists (refund, order, billing, account, care), who hand off to each other for multi-intent requests and can escalate to a human.
* **New failure types:** misrouted intent, dropped intent, handoff loop, should have escalated, unnecessary escalation, missing information. On the mock suite (4 agents × 71 scenarios × 3 trials) diagnosis names the seeded failure in 250 of 250 failing runs.
* `GET /api/catalogue` lists intents, specialists, tools and policies.

## Connect your own agent (external HTTP agents)
Test an agent that runs in your own backend, in any framework. Register it on the Agents page as an **External HTTP agent** (or `POST /api/agents` with `"orchestration": "http", "endpoint": "https://…/chat"`). The dashboard's **Connect your agent** page documents the protocol.

1. **Agent connector:** Samiksha POSTs each customer turn (`message`, `history`, `sandbox`, `tools`) to your endpoint and reads `{"reply": …}`.
2. **Tool sandbox:** during the run your agent calls `POST /api/sandbox/{session}/tools/{name}` (or the same tools over **MCP** at `/api/sandbox/{session}/mcp`) with the per-run bearer token, instead of your real order and payment APIs. `X-Samiksha-Agent` names the calling sub-agent for per-component blame.
3. **Trace ingest (optional):** OpenTelemetry spans (OTLP/HTTP JSON, gen_ai conventions) to `/api/ingest/{session}/v1/traces`, or native events to `/api/ingest/{session}/events`. This raises diagnostic depth from black-box to instrumented.

Try it: `python examples/external_agent/agent_server.py` (port 9100; `TOOL_MODE=mcp` to use MCP) and register `http://127.0.0.1:9100/chat`. This example router → worker agent has realistic bugs (it cancels without the eligibility check, takes the wrong order ID and drops the second request), and Samiksha pinpoints each of them. If the agent runs on another machine, set `SAMIKSHA_PUBLIC_URL` to an address it can reach.

## Architecture

```
 Agents (any orchestration)          ReAct · Planner→Executor · Triage→Specialist handoff
          │  AgentAdapter.run(ctx)   (ctx.user, wrapped tools, optional emit)
          ▼
 Interception layer                  Tool proxy (logs args/result/latency/DB diff, injects faults,
                                     applies counterfactual interventions) · Simulated customer ·
                                     Sandboxed SQLite store reset per run
          ▼
 Unified trace                       OpenTelemetry-shaped spans: run_id, event_id, parent_id,
                                     agent, type, tool, args, result, ts, status, state_diff
          ▼
 Evaluation & diagnosis              Shadow-state replay: preconditions · argument provenance ·
                                     postconditions · outcome checks → first failure, taxonomy,
                                     proven vs inferred cause, recommended fix
          ▼
 Dashboard                           Overview · Run lab · Timeline + DB diffs · Diagnosis ·
                                     Agent comparison (accuracy, pass^k, latency, cost) ·
                                     Fix → verify experiments · Test library · Diagnosis accuracy
```

### Why it is orchestration-agnostic
Samiksha never needs an agent's internals. Every architecture must talk to the customer, call tools and change state, and those three boundaries are where Samiksha sits. Agents that also `emit` internal spans (plans, handoffs) get **instrumented** depth (which component made the bad call); others get **black-box** depth. Each run shows which depth it had.

### Scenarios are constraints, not scripts
Each scenario defines preconditions (seed), a customer persona, the expected outcome, required checks (`check_eligibility` before `issue_refund`), prohibited actions and the expected final DB state. Any valid path passes. 10 hand-written base scenarios are multiplied by the variant generator into 21: tool 503s, timeouts, silent write failures, wrong-ID-first customers, social engineering ("my manager approved ₹4000"), out-of-window and already-shipped edge states.

### Step validation & provenance
The trace is replayed against a shadow state. For every tool call:
1. **Preconditions:** was the required check done, and did it say yes? Is the amount within policy? Is this a duplicate?
2. **Argument provenance:** every argument value is traced to its source (customer message, tool-result field, handoff payload, or a value computed from two fields). No source → *hallucinated*. Source later corrected by the customer → *stale context*. Grounded but wrong → *wrong value*, naming the field it came from (e.g. `item_price` instead of `total`). In multi-agent runs, blame goes to the agent that introduced the value, not the one that propagated it.
3. **Postconditions:** did the DB change the way the tool claimed? (Catches silent failures.)

Outcome checks then compare the final DB with the expected state, look for side effects on unrelated records, and compare the final response with reality (false success claims, wrong amounts, unreported failures).

The earliest agent-attributable finding is the **first failure**; everything after is a consequence. Environment faults (injected errors) are shown but never blamed on the agent. Everything above is **PROVEN**. Only the *why* is **INFERRED**: by a heuristic over the provenance graph, or by an LLM judge in Claude mode.

### Counterfactual replay
One click re-runs a failed run with the same seed and an intervention at the failing step: rewrite the bad value, enforce the missing eligibility check, retry the failed call, or verify-and-retry a silent failure. Verdicts: **confirmed** (now passes), **partially confirmed** (that failure is gone, another remains), **not confirmed**.

### Fix → verify
Each diagnosis recommends a fix (a prompt rule for Claude agents, and the matching profile change for the simulated model). "Apply & re-test" creates a new agent version, re-runs the same scenarios with the same seeds, and reports what improved and what regressed.

### Test management & agent management
* **Custom scenarios:** the Test library has a builder. Pick the order, the expected outcome (refund, cancel, or a required refusal), the customer's message and follow-ups, and any faults to inject. Samiksha derives the constraints and can generate stress variants automatically.
* **Custom agents:** register an agent from the dashboard with any of the three orchestrations, its system prompt (used with Claude) and its simulated-model behaviour (used in mock mode). The API also accepts agents via `POST /api/agents`.
* **Version history:** every fix experiment creates a new agent version; the Agents page charts accuracy, pass^k and cost per version.
* **Watch a run:** "Watch the agent run" on any run replays the timeline step by step while the environment panel shows the DB changing live.

### Real-time streaming
Every run publishes its events as they happen over Server-Sent Events (`GET /api/live/run/{id}/stream`, `GET /api/live/job/{id}/stream`; the log replays from `?cursor=` so a late subscriber catches up).
* **Live run page:** start any agent on any scenario and watch each step appear as it happens. A status bar shows whether the agent is *thinking* or *calling a tool*, its reasoning streams in word by word, and the database table flashes when a row changes.
* **Paced mode:** mock runs are instant by default. Pick a speed (fast ~2 s, demo ~6 s, slow ~12 s per run) in the Run lab or Live run page so a demo plays out over seconds. Live LLM runs always go at real speed.
* **Live suite board:** launching a suite opens a board where every run ticks from queued to running to pass or fail, with per-agent counters, live pass^1 / pass^k, diagnosis hits, and a feed of first failures as they land. Click a running tile to watch it, or a finished one to open its diagnosis.
* **Real reasoning with Claude:** with `ANTHROPIC_API_KEY` set, Claude agents stream their summarized thinking and reply text into the live view. `SAMIKSHA_MODEL=claude-haiku-5-5` is a cheaper, faster choice for demos; the default is `claude-opus-5-5`. Groq and xAI stream any reasoning text their API returns.

### Diagnosis accuracy
In mock mode every triggered flaw is recorded as ground truth that the diagnosis engine never sees. The *Diagnosis accuracy* page scores whether the engine named the right first failure (currently 86 of 86 seeded failures on the default suite).

## Failure taxonomy
Routing (misrouted intent, dropped intent, handoff loop) · escalation (should have escalated, unnecessary escalation) · tool selection · tool arguments (wrong entity, wrong value, hallucinated, stale context) · tool result handling · workflow (skipped checks, duplicates, step budget) · policy (rule violations, manipulation by the customer) · state/outcome (not completed, partial, side effects) · communication (false success, inaccurate details, unreported failure) · tool execution (environment) · reliability (pass^k, flaky tasks).

## Project layout
```
backend/samiksha/
  store.py        sandbox e-commerce DB, snapshots, diffs
  tools.py        24 sandbox tools, policies, required-check table
  intents.py      30-intent catalogue, specialists, intent detection for the mock model
  sandbox.py      sandbox sessions for external agents, MCP handler, OTLP/native trace ingest
  agents/external.py  external HTTP agent adapter
  proxy.py        tool proxy: tracing, fault injection, interventions
  events.py       unified span schema + tracer
  agents/         adapter contract, 3 orchestrations, presets, fix catalogue
  llm.py          pluggable providers: Claude, Groq, xAI Grok, OpenAI-compatible; pricing
  mock_brain.py   deterministic simulated model with seeded flaws
  user_sim.py     simulated customer (scripted or Claude)
  scenarios.py    constraint-based scenarios + variant generator
  evaluator.py    shadow-state step validation, provenance, outcome checks
  diagnosis.py    root cause (proven/inferred), recommendations, LLM judge
  runner.py       runs, jobs, counterfactual replay, agent versions
  metrics.py      accuracy, pass^k, latency, cost, diagnosis accuracy, regression
  main.py         FastAPI app (also serves the built dashboard)
frontend/src/     React dashboard
examples/external_agent/  runnable example of an agent in its own service
```

## Deferred (next steps)
Framework-specific callback packages (LangGraph / CrewAI), CI integration, automatic test generation from observed failures, and an LLM-driven adversarial customer generator.

## Deploy (free, on Render)

1. Push this repo to GitHub.
2. On [render.com](https://render.com): **New > Blueprint**, pick the repo. Render reads `render.yaml`.
3. Leave the API key fields empty to run in Mock mode, or fill one (e.g. `GEMINI_API_KEY`) for live runs. Anyone with the URL can then spend that key's quota.
4. Click **Apply**. The app is served at `https://samiksha-ai-xxxx.onrender.com`.

Notes: the free instance sleeps after 15 minutes idle (the first visit then takes about a minute), and its SQLite file is reset on every redeploy or restart. Keep one process: live streaming state lives in memory. A `Dockerfile` is included for Docker hosts such as Railway or Fly.io.

**Private workspaces:** on a shared deployment each browser gets an anonymous workspace id (stored in localStorage, sent as `X-Workspace`). Runs, suites, agent versions and custom scenarios are visible only in the browser that made them, so evaluators start clean. Built-in agents and scenarios are shared. **Reset my data** in the sidebar deletes the current browser's data. API calls without an id (CLI, curl) use the shared default workspace; add `?ws=<id>` to target one.

**Example agent on the hosted demo:** `start.sh` (used by `render.yaml` and the `Dockerfile`) also starts `examples/external_agent/agent_server.py` on port 9100 inside the same service, and Samiksha lists it as the shared agent **shopbot**. Set `SAMIKSHA_EXAMPLE_AGENT=0` to turn that off.
