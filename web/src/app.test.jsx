import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import Card from './Card.jsx'
import { Header } from './App.jsx'
import { AddProject, EventLog, TokenView } from './Views.jsx'
import { MOCK_CARDS, applyMessage, formatTokens, subscribe, totals } from './api.js'

afterEach(cleanup)
const [running, needsYou, , idle] = MOCK_CARDS
const NOW = Date.parse('2026-12-08T10:15:00Z')

describe('Card', () => {
  it('running: task, current action, subagent tree with tokens, context bar', () => {
    render(<Card card={running} now={NOW} />)
    expect(screen.getByText('Running')).toBeTruthy()
    expect(screen.getByText('Add a wake-word listener and test it')).toBeTruthy()
    expect(screen.getByText('Edit · src/audio/wake.py')).toBeTruthy()
    expect(screen.getByText('test-runner')).toBeTruthy()
    expect(screen.getByText('Run the audio tests')).toBeTruthy()
    expect(screen.getByText('Bash · pytest tests/test_wake.py')).toBeTruthy()
    expect(screen.getByText('18k')).toBeTruthy()
    expect(screen.getByText('1 running · 1 done')).toBeTruthy()
    expect(screen.getByText('186k')).toBeTruthy()
    expect(screen.getByRole('meter').getAttribute('aria-valuenow')).toBe('41')
    expect(screen.queryByText('Waiting on you')).toBeNull()
  })

  it('needs_you: shows what it is waiting on and no subagents', () => {
    render(<Card card={needsYou} now={NOW} />)
    expect(screen.getByText('Needs you')).toBeTruthy()
    expect(screen.getByText('Waiting on you')).toBeTruthy()
    expect(screen.getByText('Approve: run pytest -x (Bash)')).toBeTruthy()
    expect(screen.getByText('None in this turn')).toBeTruthy()
  })

  it('idle: shows age, last task, tokens and a resume button; no steps', () => {
    render(<Card card={idle} now={NOW} />)
    expect(screen.getByText('Idle 1d')).toBeTruthy()
    expect(screen.getByText('Last task')).toBeTruthy()
    expect(screen.getByText('Tokens today')).toBeTruthy()
    expect(screen.queryByText(/Next|Blockers|Step/)).toBeNull()
    expect(screen.getByRole('button', { name: 'Resume session' })).toBeTruthy()
  })

  it('open session asks the server to open a terminal', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true }) })
    vi.stubGlobal('fetch', fetchMock)
    render(<Card card={running} now={NOW} />)
    fireEvent.click(screen.getByRole('button', { name: 'Open session' }))
    expect(await screen.findByText('Opened in a new terminal window')).toBeTruthy()
    expect(fetchMock).toHaveBeenCalledWith('/api/projects/jarvis-assistant/open', expect.objectContaining({ method: 'POST' }))
    vi.unstubAllGlobals()
  })

  it('open session falls back to copying the command when the server refuses', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 409, json: async () => ({ detail: 'no session yet' }) }))
    const writeText = vi.fn().mockResolvedValue()
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    render(<Card card={running} now={NOW} />)
    fireEvent.click(screen.getByRole('button', { name: 'Open session' }))
    expect(await screen.findByText(/no session yet.*Command copied instead/)).toBeTruthy()
    expect(writeText).toHaveBeenCalledWith('claude --resume a91f3c2e-0000')
    vi.unstubAllGlobals()
  })

  it('opened: yellow Opened badge; chat list opens the chosen chat', async () => {
    const fetchMock = vi.fn(async (url) => ({ ok: true, json: async () => (url.endsWith('/chats')
      ? [{ session_id: 's-1', title: 'Secondary research', last_active: '2026-12-08T09:15:00Z', live: false }]
      : { ok: true }) }))
    vi.stubGlobal('fetch', fetchMock)
    const { container } = render(<Card card={{ ...idle, status: 'opened' }} now={NOW} />)
    expect(screen.getByText('Opened')).toBeTruthy()
    expect(container.querySelector('.badge.opened')).toBeTruthy()
    const details = container.querySelector('details.chats')
    details.open = true
    fireEvent(details, new Event('toggle'))
    expect(await screen.findByText('Secondary research')).toBeTruthy()
    expect(screen.getByText('1h')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Open chat Secondary research' }))
    await vi.waitFor(() => expect(fetchMock).toHaveBeenLastCalledWith('/api/projects/expense-tracker/open',
      expect.objectContaining({ body: JSON.stringify({ session_id: 's-1' }) })))
    vi.unstubAllGlobals()
  })

  it('no session yet: one-click Start session opens a fresh chat', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true }) })
    vi.stubGlobal('fetch', fetchMock)
    render(<Card card={MOCK_CARDS[4]} now={NOW} />)
    expect(screen.getByText('Idle')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Start session' }))
    expect(await screen.findByText('Opened in a new terminal window')).toBeTruthy()
    expect(fetchMock).toHaveBeenCalledWith('/api/projects/new-idea/open', expect.objectContaining({ method: 'POST' }))
    vi.unstubAllGlobals()
  })
})

describe('header totals', () => {
  it('counts statuses and sums tokens', () => {
    expect(totals(MOCK_CARDS)).toEqual({ running: 2, waiting: 1, tokens: 412000 })
    render(<Header cards={MOCK_CARDS} />)
    expect(screen.getByText('412k')).toBeTruthy()
  })
  it('formats tokens', () => {
    expect([formatTokens(0), formatTokens(999), formatTokens(186000), formatTokens(2410000)])
      .toEqual(['0', '999', '186k', '2.4M'])
  })
})

describe('ws message handling', () => {
  it('snapshot replaces everything, project updates one card or adds it', () => {
    let cards = applyMessage(MOCK_CARDS, { type: 'snapshot', projects: [running, idle] })
    expect(cards.map((c) => c.id)).toEqual(['jarvis-assistant', 'expense-tracker'])
    cards = applyMessage(cards, { type: 'project', project: { ...idle, status: 'running' } })
    expect(cards.map((c) => c.status)).toEqual(['running', 'running'])
    cards = applyMessage(cards, { type: 'project', project: needsYou })
    expect(cards).toHaveLength(3)
    expect(applyMessage(cards, { type: 'nonsense' })).toBe(cards)
  })

  it('subscribe parses frames and reconnects after 2 s', () => {
    vi.useFakeTimers()
    const sockets = []
    class FakeWS { constructor(url) { this.url = url; sockets.push(this) } close() {} }
    const seen = []
    const stop = subscribe((c) => seen.push(c), { mock: false, WS: FakeWS, url: 'ws://x/ws' })
    sockets[0].onmessage({ data: JSON.stringify({ type: 'snapshot', projects: [running] }) })
    sockets[0].onmessage({ data: 'not json' })
    sockets[0].onmessage({ data: JSON.stringify({ type: 'project', project: { ...running, status: 'idle' } }) })
    expect(seen.map((c) => c[0].status)).toEqual(['running', 'idle'])
    sockets[0].onclose()
    vi.advanceTimersByTime(1999)
    expect(sockets).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(sockets).toHaveLength(2)
    stop()
    sockets[1].onclose()
    vi.advanceTimersByTime(5000)
    expect(sockets).toHaveLength(2)
    vi.useRealTimers()
  })
})

it('reports connection status and shows the disconnected pill', () => {
  const sockets = []
  class FakeWS { constructor() { sockets.push(this) } close() {} }
  const status = []
  const stop = subscribe(() => {}, { mock: false, WS: FakeWS, url: 'ws://x', onStatus: (s) => status.push(s) })
  sockets[0].onopen()
  sockets[0].onclose()
  stop()
  expect(status).toEqual([true, false])
  render(<Header cards={[]} online={false} />)
  expect(screen.getByRole('status').textContent).toMatch(/Disconnected/)
})

describe('views', () => {
  const reply = (byUrl) => vi.fn(async (url, opts) => {
    const key = Object.keys(byUrl).find((k) => url.startsWith(k))
    const body = typeof byUrl[key] === 'function' ? byUrl[key](opts) : byUrl[key]
    return { ok: true, json: async () => body }
  })
  afterEach(() => vi.unstubAllGlobals())

  it('token usage shows per-project totals', async () => {
    const today = new Date()
    const d = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
    vi.stubGlobal('fetch', reply({ '/api/tokens': [{ date: d, project_id: 'jarvis-assistant', tokens: 186000, cache_read: 5000 }] }))
    render(<TokenView cards={MOCK_CARDS} />)
    const row = (await screen.findByRole('rowheader', { name: 'jarvis-assistant' })).closest('tr')
    expect(row.textContent).toContain('186k')
    expect(screen.queryByText(/later phase/)).toBeNull()
  })

  it('event log lists events and filters by project', async () => {
    const fetchMock = reply({ '/api/events': [{ id: 1, ts: '2026-12-08T10:00:00Z', project_id: 'client-api', session_id: 'e5d2aaaa-1',
      event: 'Notification', tool_name: null, file_path: null, agent_type: null, message: 'Approve: run pytest' }] })
    vi.stubGlobal('fetch', fetchMock)
    render(<EventLog cards={MOCK_CARDS} />)
    expect(await screen.findByText('Approve: run pytest')).toBeTruthy()
    fireEvent.change(screen.getByLabelText(/Project/), { target: { value: 'client-api' } })
    await vi.waitFor(() => expect(fetchMock).toHaveBeenLastCalledWith('/api/events?limit=300&project=client-api', {}))
  })

  it('add project lists new sessions and adds one', async () => {
    let added = null
    vi.stubGlobal('fetch', reply({
      '/api/discover': () => [{ path: 'C:/p/new-app', sessions: 2, last_active: '2026-12-08T10:00:00Z', registered: !!added, project_id: added }],
      '/api/projects': (opts) => { added = JSON.parse(opts.body).path && 'new-app'; return { id: 'new-app' } },
    }))
    render(<AddProject />)
    expect(await screen.findByText('C:/p/new-app')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    expect(await screen.findByText('Tracked as new-app')).toBeTruthy()
  })
})
