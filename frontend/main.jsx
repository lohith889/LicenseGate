import React, {useEffect, useState} from 'react'
import {createRoot} from 'react-dom/client'
import './style.css'

const days = n => n == null ? '—' : n.toFixed(2) + ' d'

async function call(path, method = 'GET') {
  const res = await fetch('/api/console/' + path, {method, headers: {'X-LG-Console': '1'}})
  if (!res.ok) throw Error(String(res.status))
  return res.json()
}

function Feed() {
  const [events, setEvents] = useState([])
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let last = 0, live = true
    async function poll() {
      try {
        const {events: fresh} = await call('feed?after=' + last)
        if (!live) return
        setFailed(false)
        if (fresh.length) {
          last = fresh[fresh.length - 1].id
          setEvents(old => [...fresh.reverse(), ...old].slice(0, 200))
        }
      } catch { if (live) setFailed(true) }
    }
    poll()
    const timer = setInterval(poll, 2000)
    return () => { live = false; clearInterval(timer) }
  }, [])
  return <section><h2>Live traffic</h2>
    {failed && <p role="alert">Feed unavailable. Retrying.</p>}
    <table><thead><tr>{['Time','Vendor','Service','Team','Env','Request','Status','ms','Outcome'].map(h=><th key={h}>{h}</th>)}</tr></thead>
    <tbody>{events.map(e=><tr key={e.id}><td>{e.ts}</td><td>{e.vendor ?? '—'}</td><td>{e.service ?? '—'}</td>
      <td>{e.team ?? '—'}</td><td>{e.env ?? '—'}</td><td>{e.method} {e.endpoint}</td>
      <td>{e.status_code}</td><td>{e.latency_ms}</td><td>{e.outcome}</td></tr>)}</tbody></table>
    {!events.length && <p>No requests yet.</p>}</section>
}

function Keys({role}) {
  const [keys, setKeys] = useState([])
  const [error, setError] = useState('')
  const load = () => call('keys').then(setKeys).catch(() => setError('Could not load keys.'))
  useEffect(() => { load() }, [])
  async function revoke(id) {
    if (!window.confirm('Revoke this key? The service stops on its next call.')) return
    try { await call('keys/' + id + '/revoke', 'POST'); load() } catch { setError('Revoke failed.') }
  }
  return <section><h2>Virtual keys</h2>{error && <p role="alert">{error}</p>}
    <table><thead><tr>{['Prefix','Service','Team','Env','Priority','Expires','Active',''].map(h=><th key={h}>{h}</th>)}</tr></thead>
    <tbody>{keys.map(k=><tr key={k.id}><td>{k.prefix}</td><td>{k.service}</td><td>{k.team}</td><td>{k.env}</td>
      <td>{k.priority}</td><td>{k.expires_at ?? '—'}</td><td>{k.is_active ? 'yes' : 'revoked'}</td>
      <td>{role === 'admin' && k.is_active && <button onClick={() => revoke(k.id)}>Revoke</button>}</td></tr>)}</tbody></table>
  </section>
}

function Console() {
  const [data, setData] = useState(null)
  const [audit, setAudit] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  async function run(action, token) {
    setBusy(true)
    setError('')
    setAudit(null)
    try {
      const res = await fetch('/api/console/' + action, {
        method: ['login','logout'].includes(action) ? 'POST' : 'GET',
        headers: {'X-LG-Console':'1', 'Content-Type':'application/json'},
        body: token ? JSON.stringify({token}) : undefined
      })
      if (res.status === 401) {
        setData(null)
        if (action === 'login') setError('Check your console token.')
        return
      }
      if (!res.ok) throw Error()
      if (action === 'login') return await run('overview')
      if (action === 'logout') setData(null)
      else if (action === 'audit') setAudit(await res.json())
      else setData(await res.json())
    } catch {
      setError('Request failed. Check the HTTPS connection and retry.')
    } finally { setBusy(false) }
  }
  useEffect(() => { run('overview') }, [])
  useEffect(() => {
    if (!data) return
    const timer = setTimeout(() => run('overview'), 60000)
    return () => clearTimeout(timer)
  }, [data])
  return <>
    <header><strong>◈ LicenseGate</strong>{data && <>{data.role}
      <button disabled={busy} onClick={()=>run('logout')}>Sign out</button></>}</header>
    <main>{error && <p role="alert">{error}</p>}
    {!data ? <form onSubmit={e=>{
      e.preventDefault()
      const input = e.currentTarget.elements.token
      run('login',input.value)
      input.value=''
    }}>
      <small>CONTROL PLANE</small><h1>Sign in</h1>
      <label>Console token<input required type="password" name="token" autoComplete="off"/></label>
      <button disabled={busy}>Continue →</button>
    </form> : <>
      <small>CONTROL PLANE / OVERVIEW</small>
      <h1>Quota outlook</h1>
      <p>Time to the effective limit at the observed request rate. Ranges reflect faster and slower traffic.</p>
      <section><table><thead><tr>{['Active policy','Window','Limit','Requests / day','Time left','Range'].map(h=><th key={h}>{h}</th>)}</tr></thead>
      <tbody>{data.forecasts.map(f=><tr key={f.vendor}>
        <td><b>{f.vendor}</b></td><td>{f.window ?? '—'}</td><td>{f.quota ?? '—'}</td>
        <td>{f.requests_per_day?.toFixed(1) ?? '—'}</td>
        <td>{f.days_to_limit == null ? f.status.replaceAll('_',' ') : days(f.days_to_limit)}</td>
        <td>{days(f.earliest_days)} – {days(f.latest_days)}</td>
      </tr>)}</tbody></table>
      {!data.forecasts.length && <p>No active policies. Forecasts appear after policy activation.</p>}</section>
      <button disabled={busy} onClick={()=>run('overview')}>Refresh</button>
      {data.role==='admin' && <button disabled={busy} onClick={()=>run('audit')}>Verify audit chains</button>}
      <Feed/>
      {data.role !== 'viewer' && <Keys role={data.role}/>}
      {audit && Object.entries(audit).map(([name,r])=><p key={name}>{name.replaceAll('_',' ')} · {r.rows} rows · {r.ok?'Verified':'Verification failed'}</p>)}
    </>}</main></>
}
createRoot(document.getElementById('root')).render(<Console/>)
