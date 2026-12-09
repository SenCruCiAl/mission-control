import { useEffect, useState } from 'react'
import Card from './Card.jsx'
import { AddProject, EventLog, TokenView } from './Views.jsx'
import { formatTokens, subscribe, totals } from './api.js'

const STATUS_TEXT = { running: 'running', needs_you: 'needs you', opened: 'opened', idle: 'idle' }

export function Header({ cards, online = true }) {
  const t = totals(cards)
  return (
    <header className="top">
      <h1>All projects</h1>
      <ul className="pills" aria-label="Totals">
        <li>Running <b>{t.running}</b></li>
        <li>Waiting on you <b>{t.waiting}</b></li>
        <li>Tokens today <b>{formatTokens(t.tokens)}</b></li>
        {!online && <li className="offline" role="status">Disconnected: showing last known data</li>}
      </ul>
    </header>
  )
}

function Sidebar({ cards, view, setView, selected, onPick }) {
  const group = (g) => cards.filter((c) => c.group === g)
  return (
    <nav className="side" aria-label="Mission Control">
      <p className="brand">Mission <span>Control</span></p>
      {['personal', 'professional'].map((g) => (
        <div key={g}>
          <h2>{g}</h2>
          <ul>
            {group(g).map((c) => (
              <li key={c.id}>
                <button type="button" className={`proj ${selected === c.id ? 'on' : ''}`}
                  aria-current={selected === c.id || undefined} onClick={() => onPick(c.id)}>
                  <span className={`dot ${c.status}`} aria-hidden="true" />
                  {c.id}
                  <span className="sr">, {STATUS_TEXT[c.status] ?? c.status}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      ))}
      <h2>Views</h2>
      <ul>
        {[['projects', 'Projects'], ['tokens', 'Token usage'], ['events', 'Event log'], ['add', '+ Add project']].map(([id, name]) => (
          <li key={id}>
            <button type="button" className={`view ${view === id ? 'on' : ''}`}
              aria-current={view === id ? 'page' : undefined} onClick={() => setView(id)}>{name}</button>
          </li>
        ))}
      </ul>
    </nav>
  )
}

export default function App() {
  const [cards, setCards] = useState([])
  const [view, setView] = useState('projects')
  const [selected, setSelected] = useState(null)

  const [online, setOnline] = useState(true)
  const [, setTick] = useState(0) // re-render every minute so ages stay fresh
  useEffect(() => subscribe(setCards, { onStatus: setOnline }), [])
  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), 60_000) // keep "Idle 5m" ages fresh
    return () => clearInterval(id)
  }, [])

  const pick = (id) => {
    setSelected(id)
    setView('projects')
    // let the grid mount, then bring the card into view
    const behavior = matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
    requestAnimationFrame(() => document.getElementById(`card-${id}`)?.scrollIntoView({ behavior, block: 'nearest' }))
  }

  return (
    <div className="shell">
      <Sidebar cards={cards} view={view} setView={setView} selected={selected} onPick={pick} />
      <main>
        <Header cards={cards} online={online} />
        {view === 'projects' ? (
          <div className="canvas">
            <div className="grid">
              {cards.map((card) => <Card key={card.id} card={card} now={Date.now()} />)}
            </div>
          </div>
        ) : view === 'tokens' ? (
          <TokenView cards={cards} />
        ) : view === 'events' ? (
          <EventLog cards={cards} />
        ) : (
          <AddProject />
        )}
        <footer>
          Data: hooks → SQLite (live status, activity, subagents) · ~/.claude/projects/*.jsonl (tokens)
        </footer>
      </main>
    </div>
  )
}
