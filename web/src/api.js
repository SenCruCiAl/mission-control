// The only module that owns data: mock cards (docs/api.md §7 examples) or the live /ws feed.

export const MOCK = import.meta.env.VITE_MOCK === '1'

export const MOCK_CARDS = [
  {
    id: 'jarvis-assistant', group: 'personal', path: 'C:\\Users\\you\\Projects\\jarvis-assistant',
    status: 'running', session_id: 'a91f3c2e-0000', last_event_at: '2026-12-08T10:14:03Z', waiting_on: null,
    task: 'Add a wake-word listener and test it',
    now: { text: 'Edit · src/audio/wake.py', at: '2026-12-08T10:14:03Z' },
    editing: ['src/audio/wake.py'],
    subagents: [
      { agent_id: 'a3cf00', agent_type: 'test-runner', job: 'Run the audio tests', state: 'running',
        doing: 'Bash · pytest tests/test_wake.py', tokens: 18400 },
      { agent_id: 'a4b13c', agent_type: 'Explore', job: 'Find the mic input code', state: 'done', doing: null, tokens: 9100 },
    ],
    tokens_today: 186000, cache_read_today: 2410000, context_pct: 41,
    resume_command: 'claude --resume a91f3c2e-0000',
  },
  {
    id: 'random-forests', group: 'personal', path: 'C:\\Users\\you\\Projects\\random-forests',
    status: 'needs_you', session_id: '3c07b1d4-0000', last_event_at: '2026-12-08T10:12:40Z',
    waiting_on: 'Approve: run pytest -x (Bash)',
    task: 'Implement bootstrap sampling', now: null,
    editing: [], subagents: [], tokens_today: 97000, cache_read_today: 880000, context_pct: 63,
    resume_command: 'claude --resume 3c07b1d4-0000',
  },
  {
    id: 'client-api', group: 'professional', path: 'C:\\Users\\you\\Projects\\client-api',
    status: 'running', session_id: 'e5d2a7f0-0000', last_event_at: '2026-12-08T10:13:55Z', waiting_on: null,
    task: 'Write the auth middleware',
    now: { text: 'Agent · code-reviewer', at: '2026-12-08T10:13:55Z' },
    editing: ['app/middleware/auth.ts'],
    subagents: [{ agent_id: 'b71e02', agent_type: 'code-reviewer', job: 'Review the auth middleware', state: 'running',
      doing: 'Read · app/middleware/auth.ts', tokens: 22700 }],
    tokens_today: 129000, cache_read_today: 1300000, context_pct: 28,
    resume_command: 'claude --resume e5d2a7f0-0000',
  },
  {
    id: 'expense-tracker', group: 'personal', path: 'C:\\Users\\you\\Projects\\expense-tracker',
    status: 'idle', session_id: '05de9a11-0000', last_event_at: '2026-12-06T18:02:11Z', waiting_on: null,
    task: 'Auto-categorize transactions', now: null,
    editing: [], subagents: [], tokens_today: 0, cache_read_today: 0, context_pct: null,
    resume_command: 'claude --resume 05de9a11-0000',
  },
  {
    id: 'new-idea', group: 'personal', path: 'C:\\Users\\you\\Projects\\new-idea',
    status: 'idle', session_id: null, last_event_at: null, waiting_on: null, task: null, now: null,
    editing: [], subagents: [], tokens_today: 0, cache_read_today: 0, context_pct: null,
    resume_command: 'claude',
  },
  {
    id: 'portfolio-site', group: 'professional', path: 'C:\\Users\\you\\Projects\\portfolio-site',
    status: 'opened', session_id: '7b9e4c10-0000', last_event_at: '2026-12-08T10:09:30Z', waiting_on: null,
    task: 'Make the contact form accessible', now: null,
    editing: [], subagents: [], tokens_today: 54000, cache_read_today: 610000, context_pct: 22,
    resume_command: 'claude --resume 7b9e4c10-0000',
  },
]

// §7: a snapshot is the whole truth; a project message replaces one card (or adds a new one).
export function applyMessage(cards, msg) {
  if (msg?.type === 'snapshot') return msg.projects ?? []
  if (msg?.type === 'project' && msg.project) {
    const i = cards.findIndex((c) => c.id === msg.project.id)
    return i === -1 ? [...cards, msg.project] : cards.map((c, j) => (j === i ? msg.project : c))
  }
  return cards
}

export function totals(cards) {
  return {
    running: cards.filter((c) => c.status === 'running').length,
    waiting: cards.filter((c) => c.status === 'needs_you').length,
    tokens: cards.reduce((s, c) => s + (c.tokens_today ?? 0), 0),
  }
}

export function formatTokens(n) {
  if (n < 1000) return String(n)
  if (n < 1e6) return `${Math.round(n / 1000)}k`
  return `${(n / 1e6).toFixed(1)}M`
}

export function formatAge(iso, now = Date.now()) {
  const min = Math.max(0, Math.floor((now - Date.parse(iso)) / 60000))
  if (min < 60) return `${min}m`
  if (min < 1440) return `${Math.floor(min / 60)}h`
  return `${Math.floor(min / 1440)}d`
}

// Calls onCards with each new card list; returns a stop function.
// onStatus(true|false) reports whether the live feed is connected.
export function subscribe(onCards, { mock = MOCK, WS = globalThis.WebSocket, url, onStatus = () => {} } = {}) {
  if (mock) {
    onCards(MOCK_CARDS)
    return () => {}
  }
  url ??= `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`
  let cards = []
  let ws
  let timer
  let stopped = false
  const connect = () => {
    ws = new WS(url)
    ws.onopen = () => onStatus(true)
    ws.onmessage = (e) => {
      try {
        cards = applyMessage(cards, JSON.parse(e.data))
        onCards(cards)
      } catch {
        // ignore malformed frames
      }
    }
    ws.onclose = () => {
      onStatus(false)
      if (!stopped) timer = setTimeout(connect, 2000)
    }
  }
  connect()
  return () => {
    stopped = true
    clearTimeout(timer)
    ws.close()
  }
}

// ---- REST helpers (docs/api.md section 7). Mock mode returns sample data so the UI works without a server.

async function request(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
  return data
}

const mockDay = (i) => new Date(Date.now() - i * 86400000).toISOString().slice(0, 10)

export const openSession = (id, sessionId) => (MOCK ? Promise.resolve({ ok: true })
  : request(`/api/projects/${encodeURIComponent(id)}/open`, sessionId ? { session_id: sessionId } : {}))
export const getChats = (id) => (MOCK ? Promise.resolve(MOCK_CHATS) : request(`/api/projects/${encodeURIComponent(id)}/chats`))
export const MOCK_CHATS = [
  { session_id: 'a91f3c2e-0000', title: 'Wake-word listener', last_active: '2026-12-08T10:14:03Z', live: true },
  { session_id: 'b2220000-0000', title: 'Pick a speech-to-text model', last_active: '2026-12-07T15:02:00Z', live: false },
]
export const addProject = (path, group, setup) => request('/api/projects', { path, group, setup })

export const getTokens = (days = 14) => MOCK
  ? Promise.resolve(MOCK_CARDS.flatMap((c) => [0, 1, 2].map((i) => ({ date: mockDay(i), project_id: c.id, tokens: c.tokens_today || 40000, cache_read: 0 }))))
  : request(`/api/tokens?days=${days}`)

export const getEvents = (project) => MOCK
  ? Promise.resolve([{ id: 1, ts: new Date().toISOString(), project_id: 'jarvis-assistant', session_id: 'a91f', event: 'PreToolUse', tool_name: 'Edit', file_path: 'src/audio/wake.py', agent_type: null, message: null }])
  : request(`/api/events?limit=300${project ? `&project=${encodeURIComponent(project)}` : ''}`)

export const discover = () => (MOCK ? Promise.resolve([]) : request('/api/discover'))
