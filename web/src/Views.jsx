import { useEffect, useMemo, useState } from 'react'
import { addProject, discover, formatAge, formatTokens, getEvents, getTokens } from './api.js'

const DAYS = 14

function lastDays(n) {
  const out = []
  for (let i = n - 1; i >= 0; i--) {
    const d = new Date(Date.now() - i * 86400000)
    out.push(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`)
  }
  return out
}

// cards change on every live update, so passing them as a dependency refreshes these views without polling
export function TokenView({ cards }) {
  const [rows, setRows] = useState([])
  const [error, setError] = useState('')
  useEffect(() => {
    getTokens(DAYS).then((r) => { setRows(r); setError('') }, (e) => setError(e.message))
  }, [cards])

  const days = useMemo(() => lastDays(DAYS), [rows])
  const daily = days.map((d) => rows.filter((r) => r.date === d).reduce((s, r) => s + r.tokens, 0))
  const peak = Math.max(1, ...daily)
  const ids = [...new Set([...cards.map((c) => c.id), ...rows.map((r) => r.project_id)])]
  const sum = (id, from) => rows.filter((r) => r.project_id === id && r.date >= from).reduce((s, r) => s + r.tokens, 0)
  const cache = (id) => rows.filter((r) => r.project_id === id).reduce((s, r) => s + r.cache_read, 0)

  return (
    <section className="view-page" aria-labelledby="tok-h">
      <h2 id="tok-h">Token usage <span className="muted">last {DAYS} days, all projects</span></h2>
      {error && <p className="err">Could not load token usage: {error}</p>}
      <div className="chart" role="img"
        aria-label={`Daily tokens: ${days.map((d, i) => `${d} ${formatTokens(daily[i])}`).join(', ')}`}>
        {days.map((d, i) => (
          <div key={d} className="col" title={`${d}: ${formatTokens(daily[i])}`}>
            <span className="val">{daily[i] ? formatTokens(daily[i]) : ''}</span>
            <span className="barv" style={{ height: `${(daily[i] / peak) * 100}%` }} />
            <span className="day">{d.slice(5)}</span>
          </div>
        ))}
      </div>
      <table className="tbl">
        <thead>
          <tr><th scope="col">Project</th><th scope="col">Today</th><th scope="col">Last 7 days</th>
            <th scope="col">Last {DAYS} days</th><th scope="col">Cache reads ({DAYS} d)</th></tr>
        </thead>
        <tbody>
          {ids.map((id) => (
            <tr key={id}>
              <th scope="row">{id}</th>
              <td>{formatTokens(sum(id, days.at(-1)))}</td>
              <td>{formatTokens(sum(id, days.at(-7)))}</td>
              <td>{formatTokens(sum(id, days[0]))}</td>
              <td className="muted">{formatTokens(cache(id))}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted small">Tokens = input + cache writes + output. Cache reads are re-reads of the same context, shown separately.</p>
    </section>
  )
}

function detail(e) {
  if (e.event === 'Notification') return e.message || ''
  if (e.agent_type) return `subagent: ${e.agent_type}`
  return [e.tool_name, e.file_path].filter(Boolean).join('  ')
}

export function EventLog({ cards }) {
  const [project, setProject] = useState('')
  const [rows, setRows] = useState([])
  const [error, setError] = useState('')
  useEffect(() => {
    getEvents(project).then((r) => { setRows(r); setError('') }, (e) => setError(e.message))
  }, [project, cards])

  return (
    <section className="view-page" aria-labelledby="ev-h">
      <div className="row-head">
        <h2 id="ev-h">Event log <span className="muted">newest first, last 7 days</span></h2>
        <label>Project{' '}
          <select value={project} onChange={(e) => setProject(e.target.value)}>
            <option value="">All projects</option>
            {cards.map((c) => <option key={c.id} value={c.id}>{c.id}</option>)}
          </select>
        </label>
      </div>
      {error && <p className="err">Could not load events: {error}</p>}
      {!rows.length && !error && <p className="muted">No events yet. They appear as soon as Claude Code runs in a tracked project.</p>}
      {!!rows.length && (
        <table className="tbl events">
          <thead>
            <tr><th scope="col">Time</th><th scope="col">Project</th><th scope="col">Event</th>
              <th scope="col">Session</th><th scope="col">Detail</th></tr>
          </thead>
          <tbody>
            {rows.map((e) => (
              <tr key={e.id}>
                <td className="muted">{new Date(e.ts).toLocaleTimeString()} <span className="small">{new Date(e.ts).toLocaleDateString()}</span></td>
                <td>{e.project_id}</td>
                <td><span className={`evname ev-${e.event}`}>{e.event}</span></td>
                <td className="muted mono">{e.session_id.slice(0, 8)}</td>
                <td className="mono detail">{detail(e)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}

function AddControls({ path, onAdded }) {
  const [group, setGroup] = useState('personal')
  const [setup, setSetup] = useState(false)
  const [msg, setMsg] = useState('')
  const add = async () => {
    setMsg('Adding…')
    try {
      const card = await addProject(path, group, setup)
      setMsg(`Added as ${card.id}`)
      onAdded()
    } catch (e) {
      setMsg(e.message)
    }
  }
  return (
    <div className="add-ctl">
      <label>Group{' '}
        <select value={group} onChange={(e) => setGroup(e.target.value)}>
          <option value="personal">Personal</option>
          <option value="professional">Professional</option>
        </select>
      </label>
      <label><input type="checkbox" checked={setup} onChange={(e) => setSetup(e.target.checked)} /> Add STATUS.md + CLAUDE.md rule</label>
      <button type="button" className="open small-btn" onClick={add}>Add</button>
      {msg && <p className="small" role="status">{msg}</p>}
    </div>
  )
}

function Found({ item, onAdded }) {
  return (
    <li className="disc">
      <div>
        <p className="mono">{item.path}</p>
        <p className="muted small">
          {item.sessions} session{item.sessions === 1 ? '' : 's'} · last active {formatAge(item.last_active)} ago
        </p>
      </div>
      {item.registered ? <p className="added">Tracked as {item.project_id}</p> : <AddControls path={item.path} onAdded={onAdded} />}
    </li>
  )
}

export function AddProject() {
  const [items, setItems] = useState(null)
  const [error, setError] = useState('')
  const [manual, setManual] = useState('')
  const load = () => discover().then((r) => { setItems(r); setError('') }, (e) => setError(e.message))
  useEffect(() => { load() }, [])

  const fresh = (items || []).filter((i) => !i.registered)
  const tracked = (items || []).filter((i) => i.registered)
  return (
    <section className="view-page" aria-labelledby="add-h">
      <div className="row-head">
        <h2 id="add-h">Add project <span className="muted">every folder you have run Claude Code in</span></h2>
        <button type="button" className="open ghost small-btn" onClick={load}>Refresh</button>
      </div>
      {error && <p className="err">Could not scan sessions: {error}</p>}
      {items === null && !error && <p className="muted">Scanning your Claude Code sessions…</p>}
      {items && (
        <>
          <h3 className="sub">New sessions ({fresh.length})</h3>
          {!fresh.length && <p className="muted">Every folder with a Claude Code session is already tracked.</p>}
          <ul>{fresh.map((i) => <Found key={i.path} item={i} onAdded={load} />)}</ul>

          <h3 className="sub">Add any folder by path</h3>
          <div className="disc">
            <input className="path-in" aria-label="Folder path" placeholder="C:\path\to\project"
              value={manual} onChange={(e) => setManual(e.target.value)} />
            {manual.trim() && <AddControls path={manual.trim()} onAdded={load} />}
          </div>

          <h3 className="sub">Already tracked ({tracked.length})</h3>
          <ul>{tracked.map((i) => <Found key={i.path} item={i} onAdded={load} />)}</ul>
        </>
      )}
    </section>
  )
}
