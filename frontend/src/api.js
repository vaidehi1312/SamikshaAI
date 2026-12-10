const j = async (r) => {
  if (!r.ok) throw new Error((await r.text()) || r.statusText)
  return r.json()
}
// Anonymous per-browser workspace: everything this visitor creates is private to them.
export const WS = (() => {
  let id = localStorage.getItem('workspace')
  if (!id) {
    id = (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`).replace(/[^A-Za-z0-9-]/g, '')
    localStorage.setItem('workspace', id)
  }
  return id
})()
export const api = {
  get: (p) => fetch(`/api${p}`, { headers: { 'X-Workspace': WS } }).then(j),
  post: (p, body) => fetch(`/api${p}`, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Workspace': WS }, body: JSON.stringify(body || {}) }).then(j),
}
export async function resetWorkspace() {
  await api.post('/workspace/reset')
  ;['lastLive', 'seenDone'].forEach((k) => sessionStorage.removeItem(k))
}

export const AGENT_COLORS = ['var(--series-1)', 'var(--series-2)', 'var(--series-3)', 'var(--series-4)']
export const pct = (x) => (x == null || Number.isNaN(x) ? '–' : `${(x * 100).toFixed(1)}%`)
export const ms = (x) => (x == null ? '–' : x < 1 ? '<1 ms' : x >= 1000 ? `${(x / 1000).toFixed(2)} s` : `${Math.round(x)} ms`)
export const usd = (x) => (x == null ? '–' : `$${x < 0.01 ? x.toFixed(4) : x.toFixed(3)}`)
export const pretty = (s) => (s || '').replaceAll('_', ' ')
export const label = (s) => { const t = pretty(s); return t.charAt(0).toUpperCase() + t.slice(1) }

export async function waitJob(id, onTick) {
  for (;;) {
    const job = await api.get(`/jobs/${id}`)
    onTick && onTick(job)
    if (job.status !== 'running') return job
    await new Promise((r) => setTimeout(r, 700))
  }
}

/** Subscribe to a live SSE log. De-duplicates by seq across EventSource reconnects. */
export function subscribe(kind, id, onMsg) {
  let last = -1
  const es = new EventSource(`/api/live/${kind}/${id}/stream?ws=${WS}`)
  es.onmessage = (m) => {
    const d = JSON.parse(m.data)
    if (d.kind === 'eof' || d.kind === 'missing') { es.close(); onMsg(d); return }
    if (d.seq <= last) return
    last = d.seq
    onMsg(d)
  }
  return () => es.close()
}

export const PACES = [['fast', 'Fast (~2 s per run)'], ['demo', 'Demo (~6 s per run)'], ['slow', 'Slow (~12 s per run)'], ['instant', 'Instant']]
