import { useState } from 'react'
import { formatAge, formatTokens, openSession } from './api.js'

const LABEL = { running: 'Running', needs_you: 'Needs you', idle: 'Idle' }

function sessionLine(c) {
  const group = c.group === 'professional' ? 'Professional' : 'Personal'
  if (!c.session_id) return `${group} · no session yet`
  if (c.status === 'idle' && c.last_event_at) {
    const d = new Date(c.last_event_at).toLocaleDateString('en-GB', { day: '2-digit', month: 'short' })
    return `${group} · last session ${d}`
  }
  return `${group} · session ${c.session_id.slice(0, 4)}…`
}

function Section({ title, children }) {
  return (
    <section className="sec">
      <h3>{title}</h3>
      {children}
    </section>
  )
}

export default function Card({ card: c, now }) {
  const [copied, setCopied] = useState('')
  const idle = c.status === 'idle'
  const badge = idle && c.last_event_at ? `Idle ${formatAge(c.last_event_at, now)}` : LABEL[c.status] ?? c.status

  // Opens a terminal window already running `claude --resume <id>` in the project folder.
  const copy = async () => {
    setCopied('Opening…')
    try {
      await openSession(c.id)
      setCopied('Opened in a new terminal window')
    } catch (e) {
      try {
        await navigator.clipboard.writeText(c.resume_command)
        setCopied(`Could not open a terminal (${e.message}). Command copied instead.`)
      } catch {
        setCopied(`Could not open a terminal. Run: ${c.resume_command}`)
      }
    }
  }

  return (
    <article className={`card ${c.status}`} aria-label={c.id}>
      <header className="card-head">
        <h2>{c.id}</h2>
        <span className={`badge ${c.status}`}><span className="dot" aria-hidden="true" />{badge}</span>
      </header>
      <p className="meta">{sessionLine(c)}</p>

      {c.step?.current && <Section title="Current step"><p className="step">{c.step.current}</p></Section>}

      {!idle && c.step?.next?.length > 0 && (
        <Section title="Next">
          <ul className="next">{c.step.next.map((n) => <li key={n}>{n}</li>)}</ul>
        </Section>
      )}

      {c.status === 'needs_you' && c.waiting_on && (
        <Section title="Waiting on"><p className="warn">{c.waiting_on}</p></Section>
      )}

      {!idle && c.editing?.length > 0 && (
        <Section title="Editing now">
          <ul className="files">{c.editing.map((f) => <li key={f}><code>{f}</code></li>)}</ul>
        </Section>
      )}

      {!idle && (
        <Section title="Subagents">
          <ul className="chips">
            {c.subagents?.length
              ? c.subagents.map((a) => <li key={a.agent_id} className="chip live">{a.agent_type}</li>)
              : <li className="chip">none</li>}
          </ul>
        </Section>
      )}

      {c.step?.blockers?.length > 0 && (
        <Section title={c.step.blockers.length > 1 ? 'Blockers' : 'Blocker'}>
          <ul className="blockers">{c.step.blockers.map((b) => <li key={b}>{b}</li>)}</ul>
        </Section>
      )}

      {!idle && (
        <Section title="Tokens today">
          <div className="tokens">
            <span>{formatTokens(c.tokens_today ?? 0)}</span>
            {c.context_pct != null && <span>context {c.context_pct}%</span>}
          </div>
          {c.context_pct != null && (
            <div className="bar" role="meter" aria-label="Context used" aria-valuemin={0} aria-valuemax={100}
              aria-valuenow={c.context_pct}>
              <span style={{ width: `${c.context_pct}%` }} />
            </div>
          )}
        </Section>
      )}

      {c.resume_command && (
        <button type="button" className={`open ${idle ? 'ghost' : ''}`} onClick={copy}>
          {idle ? 'Resume session' : 'Open session'}
        </button>
      )}
      <p className="copied" role="status">{copied}</p>
    </article>
  )
}
