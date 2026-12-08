import { useState } from 'react'
import { formatAge, formatTokens, getChats, openSession } from './api.js'

const LABEL = { running: 'Running', needs_you: 'Needs you', opened: 'Opened', idle: 'Idle' }

function sessionLine(c, now) {
  const group = c.group === 'professional' ? 'Professional' : 'Personal'
  if (!c.session_id) return `${group} · no session yet`
  if (c.last_event_at) return `${group} · active ${formatAge(c.last_event_at, now)} ago`
  return `${group} · session ${c.session_id.slice(0, 8)}`
}

export default function Card({ card: c, now }) {
  const [note, setNote] = useState('')
  const idle = c.status === 'idle'
  const badge = idle && c.last_event_at ? `Idle ${formatAge(c.last_event_at, now)}` : LABEL[c.status] ?? c.status
  const button = !c.session_id ? 'Start session' : idle ? 'Resume session' : 'Open session'

  // Opens a terminal window already inside the Claude Code conversation (or a fresh one).
  const open = async (sessionId) => {
    setNote('Opening…')
    try {
      await openSession(c.id, sessionId)
      setNote('Opened in a new terminal window')
    } catch (e) {
      try {
        await navigator.clipboard.writeText(c.resume_command)
        setNote(`Could not open a terminal (${e.message}). Command copied instead.`)
      } catch {
        setNote(`Could not open a terminal. Run: ${c.resume_command}`)
      }
    }
  }

  const [chats, setChats] = useState(null)
  const loadChats = (e) => {
    if (e.currentTarget.open) getChats(c.id).then(setChats, () => setChats([]))
  }

  const subs = c.subagents ?? []
  const live = subs.filter((a) => a.state === 'running').length

  return (
    <article id={`card-${c.id}`} className={`card ${c.status}`} aria-label={c.id}>
      <header className="card-head">
        <h2>{c.id}</h2>
        <span className={`badge ${c.status}`}><span className="dot" aria-hidden="true" />{badge}</span>
      </header>
      <p className="meta">{sessionLine(c, now)}</p>

      <section className="sec">
        <h3>{idle || c.status === 'opened' ? 'Last task' : 'Task'}</h3>
        <p className="task">{c.task || <span className="muted">No task yet</span>}</p>
        {c.status === 'needs_you' && c.waiting_on
          ? <p className="now warn"><span className="lbl">Waiting on you</span>{c.waiting_on}</p>
          : c.now?.text && <p className="now"><span className="lbl">Now</span><code>{c.now.text}</code></p>}
      </section>

      <section className="sec">
        <h3>Subagents {subs.length > 0 && <span className="muted">{live} running · {subs.length - live} done</span>}</h3>
        {subs.length === 0 ? <p className="muted small">None in this turn</p> : (
          <ul className="tree">
            {subs.map((a) => (
              <li key={a.agent_id} className={a.state}>
                <div className="sub-head">
                  <span className={`dot ${a.state === 'running' ? 'running' : ''}`} aria-hidden="true" />
                  <b>{a.agent_type}</b>
                  {a.job && <span className="job">{a.job}</span>}
                  <span className="sub-tok">{formatTokens(a.tokens ?? 0)}</span>
                </div>
                <p className="doing">
                  {a.state === 'running' ? (a.doing ? <code>{a.doing}</code> : 'starting…') : 'done'}
                  <span className="sr">{a.state === 'running' ? ', running' : ''}</span>
                </p>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="sec">
        <div className="tokens">
          <span><span className="lbl">Tokens today</span> {formatTokens(c.tokens_today ?? 0)}</span>
          {c.context_pct != null && <span className="muted">context {c.context_pct}%</span>}
        </div>
        {c.context_pct != null && (
          <div className="bar" role="meter" aria-label="Context used" aria-valuemin={0} aria-valuemax={100}
            aria-valuenow={c.context_pct}>
            <span style={{ width: `${c.context_pct}%` }} />
          </div>
        )}
      </section>

      <details className="chats" onToggle={loadChats}>
        <summary>Chats</summary>
        {chats === null ? <p className="muted small">Loading…</p> : chats.length === 0
          ? <p className="muted small">No saved chats yet</p> : (
            <ul>
              {chats.map((ch) => (
                <li key={ch.session_id}>
                  <span className={`dot ${ch.live ? 'opened' : ''}`} aria-hidden="true" />
                  <span className="chat-title" title={ch.title}>{ch.title}</span>
                  <span className="muted small">{ch.live ? 'open' : formatAge(ch.last_active, now)}</span>
                  <button type="button" className="chat-open" onClick={() => open(ch.session_id)}
                    aria-label={`Open chat ${ch.title}`}>Open</button>
                </li>
              ))}
            </ul>
          )}
      </details>

      <button type="button" className={`open ${idle ? 'ghost' : ''}`} onClick={() => open()}>{button}</button>
      <p className="copied" role="status">{note}</p>
    </article>
  )
}
