import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import Card from './Card.jsx'
import { Header } from './App.jsx'
import { MOCK_CARDS, applyMessage, formatTokens, subscribe, totals } from './api.js'

afterEach(cleanup)
const [running, needsYou, , idle] = MOCK_CARDS
const NOW = Date.parse('2026-12-08T10:15:00Z')

describe('Card', () => {
  it('running: badge, next, editing, subagents, tokens, context bar', () => {
    render(<Card card={running} now={NOW} />)
    expect(screen.getByText('Running')).toBeTruthy()
    expect(screen.getByText('Hook up speech-to-text')).toBeTruthy()
    expect(screen.getByText('src/audio/wake.py')).toBeTruthy()
    expect(screen.getByText('test-runner')).toBeTruthy()
    expect(screen.getByText('186k')).toBeTruthy()
    expect(screen.getByRole('meter').getAttribute('aria-valuenow')).toBe('41')
    expect(screen.queryByText('Waiting on')).toBeNull()
  })

  it('needs_you: shows WAITING ON text and "none" subagents', () => {
    render(<Card card={needsYou} now={NOW} />)
    expect(screen.getByText('Needs you')).toBeTruthy()
    expect(screen.getByText('Waiting on')).toBeTruthy()
    expect(screen.getByText('Approve: run pytest -x (Bash)')).toBeTruthy()
    expect(screen.getByText('none')).toBeTruthy()
  })

  it('idle: shows age and blocker, hides live sections', () => {
    render(<Card card={idle} now={NOW} />)
    expect(screen.getByText('Idle 1d')).toBeTruthy()
    expect(screen.getByText('Need labelled sample transactions')).toBeTruthy()
    expect(screen.queryByText('Tokens today')).toBeNull()
    expect(screen.queryByText('Subagents')).toBeNull()
    expect(screen.getByRole('button', { name: 'Resume session' })).toBeTruthy()
  })

  it('open session copies resume_command and confirms', async () => {
    const writeText = vi.fn().mockResolvedValue()
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    render(<Card card={running} now={NOW} />)
    fireEvent.click(screen.getByRole('button', { name: 'Open session' }))
    expect(writeText).toHaveBeenCalledWith('claude --resume a91f3c2e-0000')
    expect(await screen.findByText('Copied: run it in the project folder')).toBeTruthy()
  })

  it('no session yet: no button', () => {
    render(<Card card={{ ...idle, session_id: null, last_event_at: null, resume_command: null }} now={NOW} />)
    expect(screen.getByText('Idle')).toBeTruthy()
    expect(screen.queryByRole('button')).toBeNull()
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
