import { useEffect, useState } from 'react'
import { api, resetWorkspace } from './api'
import Overview from './pages/Overview.jsx'
import Lab from './pages/Lab.jsx'
import RunDetail from './pages/RunDetail.jsx'
import Compare from './pages/Compare.jsx'
import Accuracy from './pages/Accuracy.jsx'
import Agents from './pages/Agents.jsx'
import Scenarios from './pages/Scenarios.jsx'
import LiveRun from './pages/LiveRun.jsx'
import Board from './pages/Board.jsx'
import Connect from './pages/Connect.jsx'

const I = {
  home: 'M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z',
  play: 'M7 4.5v15l12-7.5z',
  live: 'M12 12m-3 0a3 3 0 1 0 6 0a3 3 0 1 0-6 0M5.6 5.6a9 9 0 0 0 0 12.8M18.4 5.6a9 9 0 0 1 0 12.8',
  chart: 'M4 20V10M10 20V4M16 20v-7M22 20H2',
  bot: 'M12 3v3M5 9h14a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1zM9 14h.01M15 14h.01',
  list: 'M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01',
  target: 'M12 12m-9 0a9 9 0 1 0 18 0a9 9 0 1 0-18 0M12 12m-4 0a4 4 0 1 0 8 0a4 4 0 1 0-8 0',
  plug: 'M9 2v6M15 2v6M6 8h12v4a6 6 0 0 1-12 0zM12 18v4',
}
const Icon = ({ d }) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d={d} /></svg>
)

const NAV = [
  ['Test', [['overview', 'Overview', I.home], ['lab', 'Run tests', I.play], ['live', 'Watch live', I.live], ['compare', 'Results', I.chart]]],
  ['Configure', [['agents', 'Agents', I.bot], ['scenarios', 'Test library', I.list]]],
  ['More', [['accuracy', 'Diagnosis accuracy', I.target], ['connect', 'Connect your agent', I.plug]]],
]
// pages that live under a nav item
const PARENT = { board: 'lab', run: 'compare' }

export const go = (path) => { window.location.hash = `#/${path}` }

function useRoute() {
  const [hash, setHash] = useState(window.location.hash)
  useEffect(() => {
    const f = () => { setHash(window.location.hash); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', f)
    return () => window.removeEventListener('hashchange', f)
  }, [])
  const parts = hash.replace(/^#\/?/, '').split('/')
  return { page: parts[0] || 'overview', arg: parts[1] }
}

/** Suites run on the server, so they keep going when you leave the page. This pill keeps them in view. */
function SuiteTracker() {
  const [jobs, setJobs] = useState([])
  const [seen, setSeen] = useState(() => JSON.parse(sessionStorage.getItem('seenDone') || '[]'))
  useEffect(() => {
    let alive = true, t
    const tick = async () => {
      try {
        const js = await api.get('/jobs')
        if (alive) setJobs(js)
        t = setTimeout(tick, js.some((j) => j.status === 'running') ? 1500 : 2500)
      } catch { t = setTimeout(tick, 5000) }
    }
    tick()
    return () => { alive = false; clearTimeout(t) }
  }, [])
  const running = jobs.filter((j) => j.status === 'running')
  const since = Number(sessionStorage.getItem('appStart') || (sessionStorage.setItem('appStart', String(Date.now() / 1000)), Date.now() / 1000))
  const finished = jobs.filter((j) => j.status === 'done' && (j.finished || 0) > since && !seen.includes(j.id)).slice(0, 1)
  const dismiss = (id) => { const n = [...seen, id]; setSeen(n); sessionStorage.setItem('seenDone', JSON.stringify(n)) }
  if (!running.length && !finished.length) return null
  return (
    <div className="stack" style={{ gap: 6 }}>
      {running.map((j) => (
        <a key={j.id} className="suite-pill" onClick={() => go(`board/${j.id}`)}>
          <div className="row" style={{ gap: 8 }}><span className="pulse" style={{ width: 8, height: 8 }} /><b className="ellipsis" style={{ flex: 1 }}>{j.label}</b><span className="faint">{j.done}/{j.total}</span></div>
          <div className="progress" style={{ marginTop: 6 }}><div style={{ width: `${j.total ? (100 * j.done) / j.total : 0}%` }} /></div>
        </a>
      ))}
      {finished.map((j) => (
        <a key={j.id} className="suite-pill done" onClick={() => { dismiss(j.id); go(`compare/${j.id}`) }}>
          <div className="row" style={{ gap: 8 }}><span className="good-ink">✓</span><b className="ellipsis" style={{ flex: 1 }}>{j.label} finished</b>
            <span className="faint" title="Dismiss" onClick={(e) => { e.stopPropagation(); dismiss(j.id) }}>✕</span></div>
          <div className="small accent-ink">See results →</div>
        </a>
      ))}
    </div>
  )
}

const PROVIDER = { anthropic: 'Claude', groq: 'Groq', xai: 'xAI Grok', gemini: 'Gemini', openai: 'OpenAI-compatible' }

export default function App() {
  const { page, arg } = useRoute()
  const [meta, setMeta] = useState(null)
  const [theme, setTheme] = useState(localStorage.getItem('theme') || 'dark')
  useEffect(() => { api.get('/meta').then(setMeta).catch(() => {}) }, [])
  useEffect(() => { document.documentElement.dataset.theme = theme; localStorage.setItem('theme', theme) }, [theme])
  const active = PARENT[page] || page
  return (
    <div className="app">
      <aside className="side">
        <div className="brand">
          <div className="brand-mark">S</div>
          <div><div className="brand-name">Samiksha AI</div><div className="brand-sub">Agent testing & diagnosis</div></div>
        </div>
        <nav className="nav">
          {NAV.map(([group, items]) => (
            <div className="nav-group" key={group}>
              <div className="nav-label">{group}</div>
              {items.map(([k, label, icon]) => (
                <a key={k} className={active === k ? 'active' : ''} onClick={() => go(k)}><Icon d={icon} />{label}</a>
              ))}
            </div>
          ))}
        </nav>
        <div className="side-foot">
          <SuiteTracker />
          {meta && (
            <div className="mode" title={meta.has_api_key ? '' : 'Set GEMINI_API_KEY, GROQ_API_KEY, XAI_API_KEY or ANTHROPIC_API_KEY in .env to run real LLM agents.'}>
              {meta.has_api_key
                ? <><div><span className="dot" style={{ background: 'var(--good)' }} /><b>Live LLM</b></div><div className="ellipsis">{PROVIDER[meta.provider] || meta.provider} · {meta.model}</div></>
                : <><div><span className="dot" style={{ background: 'var(--text-muted)' }} /><b>Mock mode</b></div><div>No API key. Runs are simulated.</div></>}
            </div>
          )}
          <button className="theme-btn" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>{theme === 'dark' ? '☀ Light theme' : '☾ Dark theme'}</button>
          <button className="theme-btn" title="Your runs are private to this browser. This deletes them and any agents or scenarios you added."
            onClick={async () => { if (window.confirm('Delete all your runs, suites, agents and scenarios in this browser?')) { await resetWorkspace(); window.location.hash = '#/overview'; window.location.reload() } }}>↺ Reset my data</button>
        </div>
      </aside>
      <main className="main">
        {page === 'overview' && <Overview />}
        {page === 'lab' && <Lab meta={meta} />}
        {page === 'run' && <RunDetail id={arg} meta={meta} />}
        {page === 'compare' && <Compare jobArg={arg} />}
        {page === 'accuracy' && <Accuracy />}
        {page === 'agents' && <Agents meta={meta} />}
        {page === 'scenarios' && <Scenarios />}
        {page === 'connect' && <Connect />}
        {page === 'live' && <LiveRun runArg={arg} meta={meta} />}
        {page === 'board' && <Board jobId={arg || sessionStorage.getItem('lastJob')} />}
      </main>
    </div>
  )
}
