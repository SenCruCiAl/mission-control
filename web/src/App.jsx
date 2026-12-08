import { useEffect, useMemo, useState } from 'react'
import { Background, BackgroundVariant, ReactFlow, ReactFlowProvider, useReactFlow } from '@xyflow/react'
import Card from './Card.jsx'
import { AddProject, EventLog, TokenView } from './Views.jsx'
import { formatTokens, subscribe, totals } from './api.js'

const COLS = 3
const COL_W = 520
const ROW_H = 700
const STATUS_TEXT = { running: 'running', needs_you: 'needs you', idle: 'idle' }

function ProjectNode({ data }) {
  return <Card card={data.card} now={data.now} />
}
const nodeTypes = { project: ProjectNode }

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
        {[['flow', 'Flowchart'], ['tokens', 'Token usage'], ['events', 'Event log'], ['add', '+ Add project']].map(([id, name]) => (
          <li key={id}>
            <button type="button" className={`view ${view === id ? 'on' : ''}`}
              aria-current={view === id ? 'page' : undefined} onClick={() => setView(id)}>{name}</button>
          </li>
        ))}
      </ul>
    </nav>
  )
}

function Dashboard() {
  const [cards, setCards] = useState([])
  const [view, setView] = useState('flow')
  const [selected, setSelected] = useState(null)
  const flow = useReactFlow()

  const [online, setOnline] = useState(true)
  const [tick, setTick] = useState(0)
  useEffect(() => subscribe(setCards, { onStatus: setOnline }), [])
  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), 60_000) // keep "Idle 5m" ages fresh
    return () => clearInterval(id)
  }, [])

  const nodes = useMemo(() => {
    const now = Date.now()
    return cards.map((card, i) => ({
      id: card.id,
      type: 'project',
      position: { x: (i % COLS) * COL_W, y: Math.floor(i / COLS) * ROW_H },
      data: { card, now },
    }))
  }, [cards, tick])

  const pick = (id) => {
    setSelected(id)
    setView('flow')
    // let the flow view mount before panning
    const duration = matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 400
    requestAnimationFrame(() => flow.fitView({ nodes: [{ id }], duration, maxZoom: 1 }))
  }

  return (
    <div className="shell">
      <Sidebar cards={cards} view={view} setView={setView} selected={selected} onPick={pick} />
      <main>
        <Header cards={cards} online={online} />
        {view === 'flow' ? (
          <div className="canvas">
            <ReactFlow nodes={nodes} nodeTypes={nodeTypes} nodesDraggable={false} nodesConnectable={false}
              fitView fitViewOptions={{ maxZoom: 1 }} minZoom={0.3} proOptions={{ hideAttribution: true }}>
              <Background variant={BackgroundVariant.Dots} gap={24} size={1.2} color="#3a414d" />
            </ReactFlow>
          </div>
        ) : view === 'tokens' ? (
          <TokenView cards={cards} />
        ) : view === 'events' ? (
          <EventLog cards={cards} />
        ) : (
          <AddProject />
        )}
        <footer>
          Data: STATUS.md (steps) · hooks → SQLite (live status, files, subagents) · ~/.claude/projects/*.jsonl (tokens)
        </footer>
      </main>
    </div>
  )
}

export default function App() {
  return (
    <ReactFlowProvider>
      <Dashboard />
    </ReactFlowProvider>
  )
}
