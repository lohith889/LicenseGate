import React, {useEffect, useState} from 'react'
import {createRoot} from 'react-dom/client'
import './style.css'

const RANK = {viewer: 1, reviewer: 2, admin: 3}
const days = n => n == null ? '—' : n.toFixed(2) + ' d'
const show = v => v == null ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v)

class AuthError extends Error {}
const nameHint = 'Leave the name blank or use up to 32 letters (A–Z, a–z), digits, dots, underscores or hyphens. No spaces.'
async function api(path, method = 'GET', body) {
  const res = await fetch('/api/console/' + path, {
    method, headers: {'X-LG-Console': '1', 'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body)})
  if (res.status === 401) throw new AuthError()
  if (path === 'login' && res.status === 422) {
    const data = await res.json().catch(() => null)
    throw Error(data?.error?.details?.some(d => d.loc?.at(-1) === 'name')
      ? nameHint : 'Check the console token and optional name fields.')
  }
  if (res.status === 429) throw Error('Too many failed sign-in attempts. Wait 5 minutes, then try again.')
  if (!res.ok) {
    let detail = ''
    try { const j = await res.json(); detail = j.error?.message || j.detail || '' } catch {}
    throw Error(res.status === 403 ? 'Your role cannot do this.' : (detail || 'Request failed (' + res.status + ').'))
  }
  return res.status === 204 ? null : res.json()
}

function useLoad(path, every) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const load = () => api(path).then(d => { setData(d); setError('') }).catch(e => setError(e.message))
  useEffect(() => {
    load()
    if (!every) return
    const t = setInterval(load, every)
    return () => clearInterval(t)
  }, [path])
  return [data, error, load]
}

const Table = ({head, rows, empty}) => <>
  <table><thead><tr>{head.map(h => <th key={h}>{h}</th>)}</tr></thead><tbody>{rows}</tbody></table>
  {!rows.length && <p>{empty}</p>}</>

function Overview({forecasts, role}) {
  const [audit, setAudit] = useState(null)
  const [error, setError] = useState('')
  return <section><h2>Quota outlook</h2>
    <p>Time to the effective limit at the observed request rate. Ranges reflect faster and slower traffic.</p>
    <Table head={['Active policy','Window','Limit','Requests / day','Time left','Range']} empty="No active policies."
      rows={forecasts.map(f => <tr key={f.vendor}><td><b>{f.vendor}</b></td><td>{f.window ?? '—'}</td>
        <td>{f.quota ?? '—'}</td><td>{f.requests_per_day?.toFixed(1) ?? '—'}</td>
        <td>{f.days_to_limit == null ? f.status.replaceAll('_', ' ') : days(f.days_to_limit)}</td>
        <td>{days(f.earliest_days)} – {days(f.latest_days)}</td></tr>)}/>
    <h2>Reconciliation with vendor-reported counters</h2>
    <p>Counters come from vendor rate-limit headers. A gap between the vendor's count and the proxy's count means calls that did not pass through LicenseGate, or counting differences.</p>
    <Table head={['Vendor','Vendor limit','Vendor remaining','Used by vendor','Proxy used','Vendor delta','Proxy delta','Gap']}
      empty="No vendor counters observed yet (the vendor must send rate-limit headers)."
      rows={forecasts.filter(f => f.counters).map(f => { const c = f.counters
        const gap = c.vendor_delta != null && c.proxy_delta != null ? c.vendor_delta - c.proxy_delta : null
        return <tr key={f.vendor}><td>{f.vendor}</td><td>{c.limit}</td><td>{c.remaining}</td>
          <td>{c.limit - c.remaining}</td><td>{c.proxy_used}</td><td>{show(c.vendor_delta)}</td>
          <td>{show(c.proxy_delta)}</td><td>{show(gap)}</td></tr> })}/>
    {role === 'admin' && <p><button onClick={() => api('audit').then(setAudit).catch(e => setError(e.message))}>
      Verify audit chains</button></p>}
    {error && <p role="alert">{error}</p>}
    {audit && Object.entries(audit).map(([n, r]) =>
      <p key={n}>{n.replaceAll('_', ' ')} · {r.rows} rows · {r.ok ? 'Verified' : 'Verification failed'}</p>)}
  </section>
}

function Feed() {
  const [events, setEvents] = useState([])
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let last = 0, live = true
    async function poll() {
      try {
        const {events: fresh} = await api('feed?after=' + last)
        if (!live) return
        setFailed(false)
        if (fresh.length) {
          last = fresh[fresh.length - 1].id
          setEvents(old => [...fresh.reverse(), ...old].slice(0, 200))
        }
      } catch { if (live) setFailed(true) }
    }
    poll()
    const t = setInterval(poll, 1000)
    return () => { live = false; clearInterval(t) }
  }, [])
  return <section><h2>Live traffic</h2>
    {failed && <p role="alert">Feed unavailable. Retrying.</p>}
    <Table head={['Time','Vendor','Service','Team','Env','Request','Status','ms','Outcome']} empty="No requests yet."
      rows={events.map(e => <tr key={e.id}><td>{e.ts}</td><td>{show(e.vendor)}</td><td>{show(e.service)}</td>
        <td>{show(e.team)}</td><td>{show(e.env)}</td><td>{e.method} {e.endpoint}</td>
        <td>{e.status_code}</td><td>{e.latency_ms}</td><td>{e.outcome}</td></tr>)}/>
  </section>
}

function Meters() {
  const [data] = useLoad('overview', 5000)
  const [vendor, setVendor] = useState('')
  const [m, , reload] = useLoad(vendor ? 'meters/' + vendor : 'overview', 5000)
  const names = data?.forecasts.map(f => f.vendor) ?? []
  useEffect(() => { if (!vendor && names.length) setVendor(names[0]) }, [names.length])
  if (!names.length) return null
  return <section><h2>Meters</h2>
    <p><select value={vendor} onChange={e => setVendor(e.target.value)}>{names.map(n => <option key={n}>{n}</option>)}</select></p>
    {m?.vendor && <Table head={['Mode','Day','Month','Minute','Burst','Spend USD','Tokens','Effective quota','Metrics']} empty=""
      rows={[<tr key="m"><td>{show(m.activation_mode)}</td><td>{m.daily_used}</td><td>{m.monthly_used}</td>
        <td>{m.minute_used}</td><td>{m.burst_used}</td><td>{m.spend_usd}</td><td>{m.tokens_used}</td>
        <td>{show(m.effective_quota)} {m.quota_window ?? ''}</td><td>{show(m.metrics)}</td></tr>]}/>}
  </section>
}

function Issues({issues}) {
  return <ul>{issues.map((i, n) => <li key={n}><b>{i.severity === 'error' ? 'Error' : 'Warning'} {i.code}</b> at {i.path}: {i.message}</li>)}</ul>
}

function Review({id, role, onChange}) {
  const [v, error, load] = useLoad('licenses/' + id + '/review')
  const [msg, setMsg] = useState('')
  const [reason, setReason] = useState('')
  const [lb, setLb] = useState({mode: 'allow_overage', reason: '', overage_cap_pct: ''})
  const [ov, setOv] = useState({mode: 'allow_overage', minutes: 60, reason: ''})
  const [wi, setWi] = useState(null)
  const [impact] = useLoad('impact/' + (v?.vendor ?? 'none'), 10000)
  if (!v) return <p>{error || 'Loading…'}</p>
  const reviewer = RANK[role] >= RANK.reviewer, admin = role === 'admin'
  const act = (path, method = 'POST', body) => api('licenses/' + id + path, method, body)
    .then(() => { setMsg('Done.'); load(); onChange() }).catch(e => setMsg(e.message))
  const warnings = v.issues.filter(i => i.severity !== 'error').map(i => i.code + '@' + i.path)
  return <div className="review">
    <h3>{v.vendor} v{v.version} · {v.status}{v.activation_mode ? ' · ' + v.activation_mode : ''}</h3>
    <p>Source {v.source_url ?? 'pasted text'} · created by {v.created_by}{v.approved_by ? ' · approved by ' + v.approved_by : ''}</p>
    {msg && <p role="status">{msg}</p>}
    <h4>Validator</h4>{v.issues.length ? <Issues issues={v.issues}/> : <p>No issues.</p>}
    {!!v.low_confidence_unconfirmed.length && <p role="alert">Need confirmation: {v.low_confidence_unconfirmed.join(', ')}
      {reviewer && <> <button onClick={() => act('/confirm', 'POST', {fields: v.low_confidence_unconfirmed})}>Confirm these values</button></>}</p>}
    <h4>Extracted values and citations</h4>
    <Table head={['Field','Value','Confidence','Quote']} empty="No extracted fields."
      rows={Object.entries(v.fields).map(([k, m]) => <tr key={k}><td>{k}</td>
        <td>{show(m?.value ?? k.split('.').reduce((o, p) => o?.[p], v.policy))}</td>
        <td>{m?.confidence ?? '—'}</td><td className="quote">{m?.quote ?? m?.note ?? '—'}</td></tr>)}/>
    {!!v.diff_against_active?.length && <><h4>Changes against the active policy</h4>
      <Table head={['Path','Active','This draft']} empty="" rows={v.diff_against_active.map(d =>
        <tr key={d.path}><td>{d.path}</td><td>{show(d.active)}</td><td>{show(d.draft)}</td></tr>)}/></>}
    <h4>What-if replay</h4>
    <p>Runs the last 24 hours of recorded requests for this vendor through this draft. Nothing is sent to the vendor.
      <button onClick={() => api('licenses/' + id + '/what-if').then(setWi).catch(e => setMsg(e.message))}>Run replay</button></p>
    {wi && <><p>{wi.requests} requests: would allow {wi.would_allow}, would refuse {wi.would_refuse}
      {' '}(actually refused then: {wi.actually_refused}; decisions that change: {wi.decisions_that_change}).</p>
      <Table head={['Decision','Count']} empty="" rows={Object.entries(wi.by_decision).map(([k, n]) => <tr key={k}><td>{k}</td><td>{n}</td></tr>)}/>
      <p>Refused by service: {Object.entries(wi.refused_by_service).map(([k, n]) => k + ' ' + n).join(', ') || 'none'}.
        Not simulated: {wi.not_simulated.join(', ')}.</p></>}
    <h4>History</h4>
    <Table head={['When','Who','Decision','Reason']} empty="No decisions yet." rows={v.history.map((h, n) =>
      <tr key={n}><td>{h.decided_at}</td><td>{h.reviewer}</td><td>{h.decision}</td><td>{show(h.reason)}</td></tr>)}/>
    {reviewer && <p>
      {['draft', 'changes_requested'].includes(v.status) && <button onClick={() => act('/submit')}>Submit for review</button>}
      {['in_review', 'approved'].includes(v.status) && <>
        {v.status === 'in_review' && <button onClick={() => act('/approve', 'POST', {acknowledge_warnings: warnings})}>
          Approve{warnings.length ? ' (acknowledge ' + warnings.length + ' warnings)' : ''}</button>}
        <input placeholder="Reason" value={reason} onChange={e => setReason(e.target.value)}/>
        <button onClick={() => act('/request-changes', 'POST', {reason})}>Request changes</button>
        <button onClick={() => act('/reject', 'POST', {reason})}>Reject</button></>}</p>}
    {admin && v.status === 'approved' && <p>
      <button onClick={() => act('/activate', 'POST', {mode: 'observe'})}>Activate in observe mode</button>
      <button onClick={() => act('/activate', 'POST', {mode: 'enforce'})}>Activate and enforce</button></p>}
    {admin && v.status === 'active' && <>
      <p>Mode: <b>{v.activation_mode}</b> <button onClick={() => act('/mode', 'POST', {mode: v.activation_mode === 'enforce' ? 'observe' : 'enforce'})}>
        Switch to {v.activation_mode === 'enforce' ? 'observe' : 'enforce'}</button></p>
      <h4>Limit behavior (what happens at 100%)</h4>
      {impact && <p>Last {impact.hours} h: {impact.served} served, {impact.refused} refused of {impact.requests} requests; metered spend this month ${impact.spend_usd_this_month}.</p>}
      <p>Currently: <b>{show(v.policy.on_limit?.mode)}</b>{v.policy.on_limit?.active_override ? ' · override ' + show(v.policy.on_limit.active_override) : ''}</p>
      <p><select value={lb.mode} onChange={e => setLb({...lb, mode: e.target.value})}>
        {['block','allow_overage','require_approval','defer','failover','downgrade_model','throttle','alert'].map(m => <option key={m}>{m}</option>)}</select>
        <input placeholder="Overage cap % (if allow_overage)" value={lb.overage_cap_pct} onChange={e => setLb({...lb, overage_cap_pct: e.target.value})}/>
        <input placeholder="Reason (required)" value={lb.reason} onChange={e => setLb({...lb, reason: e.target.value})}/>
        <button disabled={!lb.reason} onClick={() => act('/limit-behavior', 'POST', {mode: lb.mode, reason: lb.reason,
          ...(lb.overage_cap_pct ? {overage_cap_pct: Number(lb.overage_cap_pct)} : {})})}>Apply</button></p>
      <h4>Time-boxed override</h4>
      <p><select value={ov.mode} onChange={e => setOv({...ov, mode: e.target.value})}>
        {['allow_overage','alert','block'].map(m => <option key={m}>{m}</option>)}</select>
        <input type="number" min="1" value={ov.minutes} onChange={e => setOv({...ov, minutes: Number(e.target.value)})}/>
        <input placeholder="Reason (required)" value={ov.reason} onChange={e => setOv({...ov, reason: e.target.value})}/>
        <button disabled={!ov.reason} onClick={() => act('/override', 'POST', ov)}>Start override</button>
        <button onClick={() => act('/override', 'DELETE')}>Clear override</button></p></>}
  </div>
}

function Policies({role}) {
  const reviewer = RANK[role] >= RANK.reviewer
  const [drafts, , reloadDrafts] = useLoad(reviewer ? 'licenses/drafts' : 'licenses/active')
  const [active, , reloadActive] = useLoad('licenses/active')
  const [open, setOpen] = useState(null)
  const reload = () => { reloadDrafts(); reloadActive() }
  const rows = [...(reviewer ? drafts ?? [] : []), ...(active ?? [])]
  return <section><h2>Policy review</h2>
    <Table head={['ID','Vendor','Version','Status','']} empty="No policies yet." rows={rows.map(r =>
      <tr key={r.id}><td>{r.id}</td><td>{r.vendor_slug ?? r.vendor}</td><td>{r.version}</td><td>{r.status}</td>
        <td>{reviewer && <button onClick={() => setOpen(open === r.id ? null : r.id)}>{open === r.id ? 'Close' : 'Open'}</button>}</td></tr>)}/>
    {open && <Review id={open} role={role} onChange={reload}/>}</section>
}

function Keys({role}) {
  const [keys, error, load] = useLoad('keys')
  const [msg, setMsg] = useState('')
  const [fresh, setFresh] = useState(null)
  const [form, setForm] = useState({team: '', service: '', env: 'prod', priority: 'standard'})
  const admin = role === 'admin'
  const run = (path, body) => api(path, 'POST', body).then(r => {
    if (r.key) setFresh(r); setMsg(''); load() }).catch(e => setMsg(e.message))
  return <section><h2>Virtual keys</h2>{(error || msg) && <p role="alert">{error || msg}</p>}
    {fresh && <p role="status">New key for {fresh.service} (shown once; copy it now): <code>{fresh.key}</code>
      <button onClick={() => setFresh(null)}>I have stored it</button></p>}
    <Table head={['Prefix','Service','Team','Env','Priority','Expires','Active','']} empty="No keys." rows={(keys ?? []).map(k =>
      <tr key={k.id}><td>{k.prefix}</td><td>{k.service}</td><td>{k.team}</td><td>{k.env}</td><td>{k.priority}</td>
        <td>{k.expires_at ?? '—'}</td><td>{k.is_active ? 'yes' : 'revoked'}</td>
        <td>{admin && k.is_active && <>
          <button onClick={() => window.confirm('Rotate? The old key stops working now.') && run('keys/' + k.id + '/rotate')}>Rotate</button>
          <button onClick={() => window.confirm('Revoke? The service stops on its next call.') && run('keys/' + k.id + '/revoke')}>Revoke</button></>}</td></tr>)}/>
    {admin && <p>{['team','service'].map(f => <input key={f} placeholder={f} value={form[f]} onChange={e => setForm({...form, [f]: e.target.value})}/>)}
      <select value={form.env} onChange={e => setForm({...form, env: e.target.value})}>{['dev','staging','prod'].map(x => <option key={x}>{x}</option>)}</select>
      <select value={form.priority} onChange={e => setForm({...form, priority: e.target.value})}>{['critical','standard','batch'].map(x => <option key={x}>{x}</option>)}</select>
      <button disabled={!form.team || !form.service} onClick={() => run('keys', form)}>Issue key</button></p>}
  </section>
}

function Findings({role}) {
  const [list, error, load] = useLoad('findings', 15000)
  const [msg, setMsg] = useState('')
  const reviewer = RANK[role] >= RANK.reviewer
  const triage = (id, status, reason) => {
    const body = {status, reason}
    if (status === 'suppressed') body.suppressed_until = new Date(Date.now() + 30 * 864e5).toISOString()
    api('findings/' + id, 'PATCH', body).then(() => { setMsg(''); load() }).catch(e => setMsg(e.message))
  }
  return <section><h2>Scanner findings</h2>{(error || msg) && <p role="alert">{error || msg}</p>}
    <Table head={['ID','Severity','Rule','File','Line','Status','']} empty="No findings." rows={(list ?? []).map(f =>
      <tr key={f.id}><td>{f.id}</td><td>{show(f.result?.severity)}</td><td>{show(f.result?.rule)}</td>
        <td>{show(f.result?.site?.file)}</td><td>{show(f.result?.site?.line)}</td><td>{f.status}</td>
        <td>{reviewer && <>
          <button onClick={() => triage(f.id, 'investigating', 'investigating')}>Investigate</button>
          <button onClick={() => triage(f.id, 'suppressed', 'accepted_risk')}>Suppress 30 d</button>
          <button onClick={() => triage(f.id, 'fixed', 'fixed')}>Fixed</button></>}</td></tr>)}/>
  </section>
}

function Inventory() {
  const [bom, error] = useLoad('api-bom', 30000)
  const download = () => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(bom, null, 2)], {type: 'application/json'}))
    const a = Object.assign(document.createElement('a'), {href: url, download: 'api-bom.json'})
    a.click(); URL.revokeObjectURL(url)
  }
  return <section><h2>Vendors, certificates and API-BOM</h2>{error && <p role="alert">{error}</p>}
    <Table head={['Vendor','Host','TLS min','Pinned','Certificate','Expires','Policy','Consumers','Open findings']} empty="No vendors."
      rows={(bom?.vendors ?? []).map(v => <tr key={v.vendor}><td>{v.vendor}</td><td>{v.host}</td><td>{v.minimum_tls}</td>
        <td>{v.pinned ? 'yes' : 'no'}</td><td>{v.certificate?.status ?? 'not observed'}</td>
        <td>{v.certificate?.not_after ?? '—'}</td>
        <td>{v.policy ? 'v' + v.policy.version + ' · ' + v.policy.mode + ' · on limit: ' + v.policy.on_limit : 'none'}</td>
        <td>{v.consumers.map(c => c.service + '/' + c.environment + ' (' + c.logged_requests + ')').join(', ') || '—'}</td>
        <td>{v.open_findings}</td></tr>)}/>
    {bom && <p><button onClick={download}>Download API-BOM (JSON)</button></p>}
  </section>
}

const TABS = [['overview', 'Overview', 1], ['traffic', 'Traffic', 1], ['policies', 'Policies', 1],
  ['keys', 'Keys', 2], ['findings', 'Findings', 1], ['inventory', 'Vendors & certificates', 2]]

function Console() {
  const [session, setSession] = useState(null)
  const [tab, setTab] = useState('overview')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const refresh = () => api('overview').then(setSession).catch(e => { if (e instanceof AuthError) setSession(null); else setError(e.message) })
    .finally(() => setBusy(false))
  useEffect(() => { refresh() }, [])
  useEffect(() => {
    if (!session) return
    const t = setInterval(refresh, 30000)
    return () => clearInterval(t)
  }, [session])
  async function login(token, name) {
    setBusy(true); setError('')
    try { await api('login', 'POST', {token, name}); await refresh() }
    catch (e) { setError(e instanceof AuthError ? 'That token was not accepted. Use LG_ADMIN_TOKEN from .env (or the viewer or reviewer token if you were given one).' : e.message); setBusy(false) }
  }
  const logout = () => api('logout', 'POST').catch(() => {}).finally(() => setSession(null))
  const role = session?.role, rank = RANK[role] ?? 0
  return <>
    <header><strong>◈ LicenseGate</strong>{session && <>{role}
      <button disabled={busy} onClick={logout}>Sign out</button></>}</header>
    <main>{error && <p role="alert">{error}</p>}
    {!session ? <form onSubmit={e => {
      e.preventDefault()
      const f = e.currentTarget.elements
      const name = f.name.value.trim()
      if (!/^[A-Za-z0-9._-]{0,32}$/.test(name)) {
        setError(nameHint)
        f.name.focus()
        return
      }
      login(f.token.value.trim(), name); f.token.value = ''
    }}>
      <small>CONTROL PLANE</small><h1>Sign in</h1>
      <label>Console token<input required type="password" name="token" autoComplete="off"/></label>
      <label>Your name (optional, recorded in the audit log)<input name="name" maxLength="32" placeholder="e.g. alex-smith" autoComplete="off"/></label>
      <button disabled={busy}>Continue →</button>
    </form> : <>
      <nav>{TABS.filter(t => rank >= t[2]).map(([id, label]) =>
        <button key={id} className={tab === id ? 'on' : ''} onClick={() => setTab(id)}>{label}</button>)}</nav>
      {tab === 'overview' && <><Overview forecasts={session.forecasts} role={role}/><Meters/></>}
      {tab === 'traffic' && <Feed/>}
      {tab === 'policies' && <Policies role={role}/>}
      {tab === 'keys' && <Keys role={role}/>}
      {tab === 'findings' && <Findings role={role}/>}
      {tab === 'inventory' && <Inventory/>}
    </>}</main></>
}
createRoot(document.getElementById('root')).render(<Console/>)
