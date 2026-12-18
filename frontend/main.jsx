import React, {useEffect, useMemo, useState} from 'react'
import {createRoot} from 'react-dom/client'
import '@fontsource-variable/outfit/index.css'
import './style.css'

const RANK = {viewer: 1, reviewer: 2, admin: 3}
const days = n => n == null ? '—' : n.toFixed(2) + ' d'
const money = n => n == null ? '—' : '$' + n.toFixed(2)
const show = v => v == null ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v)
const shortTime = ts => (ts || '').slice(11, 19) || '—'

const ON_LIMIT_MODES = [
  ['allow_overage', 'Allow overage (capped)'],
  ['degrade', 'Degrade (shed non-critical)'],
  ['defer', 'Defer (queue until reset)'],
  ['alert_only', 'Alert only (allow & log)'],
  ['block', 'Block (403 hard stop)'],
  ['require_approval', 'Require approval'],
]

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

async function apiPdf(path, file) {
  const res = await fetch('/api/console/' + path, {
    method: 'POST', headers: {'X-LG-Console': '1', 'Content-Type': 'application/pdf'}, body: file})
  if (res.status === 401) throw new AuthError()
  if (!res.ok) {
    let detail = ''
    try { const j = await res.json(); detail = j.error?.message || j.detail || '' } catch {}
    throw Error(res.status === 403 ? 'Your role cannot do this.' : (detail || 'Request failed (' + res.status + ').'))
  }
  return res.json()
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

const decisionBadge = outcome => {
  const o = String(outcome || '')
  if (o === 'cache_hit') return {cls: 'cache', label: 'CACHE HIT'}
  if (o.startsWith('enforced:shed')) return {cls: 'shed', label: 'SHED'}
  if (o.startsWith('enforced:defer') || o === 'still_deferred') return {cls: 'defer', label: 'DEFERRED'}
  if (o.startsWith('enforced:require_approval')) return {cls: 'alert', label: 'APPROVAL'}
  if (o.startsWith('enforced:block')) return {cls: 'alert', label: 'BLOCKED'}
  if (o.startsWith('enforced:degrade')) return {cls: 'shed', label: 'DEGRADED'}
  if (o.startsWith('observed:')) return {cls: 'quiet obs', label: 'Observed'}
  if (o === 'forwarded') return {cls: 'quiet', label: 'Forwarded'}
  return {cls: o.startsWith('LG_') ? 'alert' : 'obs', label: o || '—'}
}

const decisionKey = outcome => {
  const o = String(outcome || '')
  if (o === 'cache_hit') return 'cache'
  if (o.startsWith('enforced:shed') || o.startsWith('enforced:degrade')) return 'shed'
  if (o.startsWith('enforced:block') || o.startsWith('enforced:require_approval') || o.startsWith('LG_')) return 'block'
  if (o.startsWith('enforced:defer') || o === 'still_deferred') return 'defer'
  if (o === 'forwarded') return 'fwd'
  return 'obs'
}

const statusTag = status => {
  if (status === 'active') return 'ok'
  if (status === 'approved') return 'cache'
  if (status === 'in_review') return 'warn'
  if (status === 'rejected') return 'crit'
  return 'obs'
}

const SERIES_META = {
  total: {label: 'Total', color: '#f4f6f4'},
  fwd: {label: 'Forwarded', color: '#9ff7a3'},
  cache: {label: 'Cache HIT', color: '#7dd3fc'},
  shed: {label: 'Shed', color: '#b6a6ff'},
  block: {label: 'Blocked / Alert', color: '#ff8a8a'},
  defer: {label: 'Deferred', color: '#a5b4fc'},
  obs: {label: 'Observed', color: '#98a19b'},
}

const BAR_COLORS = {
  fwd: '#1c1e1d',
  cache: '#0ea5e9',
  shed: '#b6a6ff',
  block: '#e05555',
  defer: '#6366f1',
  obs: '#9aa39d',
}

const percentile = (vals, p) => {
  if (!vals.length) return 0
  const s = [...vals].sort((a, b) => a - b)
  return s[Math.min(s.length - 1, Math.round(p * (s.length - 1)))]
}

const BUCKET_OPTIONS = [10, 30, 60, 300, 900, 3600, 21600]
const fmtBucket = (ms, stepSec) => {
  const d = new Date(ms)
  const hh = String(d.getUTCHours()).padStart(2, '0')
  const mm = String(d.getUTCMinutes()).padStart(2, '0')
  const ss = String(d.getUTCSeconds()).padStart(2, '0')
  return stepSec < 60 ? `${hh}:${mm}:${ss}` : `${hh}:${mm}`
}

const Table = ({head, rows, empty, scrollClass = ''}) => <div className={'tbl-scroll ' + scrollClass}>
  <table><thead><tr>{head.map(h => <th key={h}>{h}</th>)}</tr></thead><tbody>{rows}</tbody></table>
  {!rows.length && <div className="empty-row">{empty}</div>}
</div>

/* ---- Shared live feed hook (catches up immediately to latest events) ---- */
function useLiveFeed(limit, role) {
  const [events, setEvents] = useState([])
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    setEvents([])
    setFailed(false)
    if (!role) return
    let last = 0, live = true, pending = false
    async function catchUp() {
      let acc = []
      while (live) {
        const {events: fresh} = await api('feed?after=' + last + '&limit=500')
        if (!live || !fresh.length) break
        last = fresh[fresh.length - 1].id
        acc = acc.concat(fresh)
        if (fresh.length < 500) break
      }
      if (live && acc.length) {
        setFailed(false)
        setEvents(old => [...acc.reverse(), ...old].slice(0, limit))
      }
    }
    async function poll() {
      if (pending) return
      pending = true
      try { await catchUp(); if (live) setFailed(false) }
      catch { if (live) setFailed(true) }
      finally { pending = false }
    }
    poll()
    const t = setInterval(poll, 1000)
    return () => { live = false; clearInterval(t) }
  }, [limit, role])
  return [events, failed]
}

/* ---- Signature Semi-Circle Arc Gauge (with policy threshold ticks) ---- */
function ArcGauge({pct, centerBig, centerSub, thresholds}) {
  if (pct == null) return <div className="gauge-unmetered">{centerSub}</div>
  const fill = Math.max(0, Math.min(100, pct))
  const arc = 'M 20 112 A 96 96 0 0 1 212 112'
  return <div className="gauge-svg-wrap">
    <svg viewBox="0 0 232 132" role="img" aria-label={`Quota ${pct.toFixed(2)}%, ${centerBig} ${centerSub}`}>
      <path d={arc} fill="none" stroke="#E87530" strokeWidth="23" strokeLinecap="round">
        <title>Remaining quota</title>
      </path>
      {fill > 0 && <g fill={pct >= 100 ? '#ac2929' : 'var(--dark)'}>
        <path d={arc} fill="none" stroke={pct >= 100 ? '#ac2929' : 'var(--dark)'} strokeWidth="23"
          pathLength="100" strokeDasharray={`${fill} 100`}/>
        <path d="M 8.5 111.5 v .5 a 11.5 11.5 0 0 0 23 0 v -.5 Z"/>
        {fill === 100 && <circle cx="212" cy="112" r="11.5"/>}
      </g>}
      {thresholds.filter(t => t > 0 && t < 100).map(t => {
        const a = Math.PI * t / 100
        return <circle key={t} cx={116 - 96 * Math.cos(a)} cy={112 - 96 * Math.sin(a)}
          r="4.5" stroke="#212221" strokeWidth="1.5" fill="white">
          <title>{t}% threshold</title>
        </circle>
      })}
      <text x="116" y="94" textAnchor="middle" fontSize={Math.min(32, 165 / centerBig.length)} fontWeight="500" fill="var(--ink)">{centerBig}</text>
      <text x="116" y="112" textAnchor="middle" fontSize="11" fill="#24472d">{centerSub}</text>
    </svg>
  </div>
}

/* ---- Signature Mini Lavender Sparkline (dot marks ACTUAL latest bucket) ---- */
function MiniSpark({events}) {
  const counts = useMemo(() => {
    const bins = Array(8).fill(0)
    const end = Math.floor(Date.parse(events[0]?.ts) / 60000)
    for (const event of events) {
      const i = 7 - (end - Math.floor(Date.parse(event.ts) / 60000))
      if (i >= 0 && i <= 7) bins[i]++
    }
    return bins
  }, [events])
  const max = Math.max(1, ...counts)
  const W = 180, H = 56
  const x = i => 8 + (i / 7) * (W - 16)
  const y = v => H - 10 - (v / max) * (H - 18)
  const d = counts.map((v, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ')
  const area = `${d} L${x(7)},${H - 6} L${x(0)},${H - 6} Z`
  return <svg width="100%" height="58" viewBox={`0 0 ${W} ${H}`} style={{display: 'block', marginTop: 4}} aria-label={`Latest bucket ${counts[7]} requests`}>
    {[0, 1, 2, 3, 4, 5, 6, 7].map(i => <line key={i} x1={x(i)} y1="6" x2={x(i)} y2={H - 6} stroke="rgba(21,23,22,0.08)" strokeWidth="1"/>)}
    <path d={area} fill="rgba(21,23,22,0.08)"/>
    <path d={d} fill="none" stroke="#151716" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/>
    <circle cx={x(7)} cy={y(counts[7])} r="4.5" fill="#9ff7a3" stroke="#151716" strokeWidth="1.5"/>
  </svg>
}

/* ---- Overview: Exact Reference 2x2 Bento + Compact Quota Outlook ---- */
function Overview({forecasts, limits, events, onOpenTraffic}) {
  const [sub, setSub] = useState('outlook')
  const [statScope, setStatScope] = useState('services')
  const withRules = (limits ?? []).filter(x => (x.rules?.length ?? 0) > 0)
  const gaugePool = [...withRules, ...limits.filter(x => !withRules.includes(x))]
  const [gaugeVendor, setGaugeVendor] = useState('')
  const chosenIdx = Math.max(0, gaugePool.findIndex(x => x.vendor === (gaugeVendor || 'geoapify')))
  const chosen = gaugePool[chosenIdx] ?? gaugePool[0]
  const stepGauge = delta => {
    if (!gaugePool.length) return
    setGaugeVendor(gaugePool[(chosenIdx + delta + gaugePool.length) % gaugePool.length].vendor)
  }
  const gaugeThresholds = [...new Set((chosen?.rules ?? []).map(r => r.threshold_pct).filter(n => n != null))]

  const enforceCount = limits.filter(x => x.mode === 'enforce').length
  const cached = events.filter(e => e.outcome === 'cache_hit').length
  const hitRate = events.length ? cached / events.length * 100 : 0
  const [cursor, setCursor] = useState(null)
  const index = Math.max(0, events.findIndex(e => e.id === cursor))
  const cycle = step => {
    const next = (index + step + events.length) % events.length
    setCursor(next ? events[next].id : null)
  }
  // Top-left Dark Hero Card: Stacked Mint + Lavender Ghost Bars
  const barGroups = useMemo(() => {
    const map = new Map()
    for (const e of events) {
      const k = (statScope === 'services' ? e.service : e.vendor) || 'other'
      if (!map.has(k)) map.set(k, {name: k.replace('-service', '').replace('-widget', ''), mint: 0, lav: 0, total: 0})
      const row = map.get(k)
      const dk = decisionKey(e.outcome)
      row.total += 1
      if (dk === 'fwd' || dk === 'cache') row.mint += 1
      else row.lav += 1
    }
    return [...map.values()].sort((a, b) => b.total - a.total).slice(0, 3)
  }, [events, statScope])
  const maxBar = Math.max(1, ...barGroups.map(b => b.total))

  const vendors = (limits ?? []).map(x => x.vendor)
  const [meterVendor, setMeterVendor] = useState('')
  const chosenMeter = meterVendor || vendors[0] || ''
  const [meterData] = useLoad(chosenMeter ? 'meters/' + chosenMeter : 'overview', 5000)

  const recentFeed = events.slice(index, index + 1)
  const chosenPct = chosen?.quota > 0 && chosen.used != null ? chosen.used * 100 / chosen.quota : null

  return <>
    {/* Row 1: Dark Stats Hero Card + Recent Monitored Requests */}
    <div className="overview-grid">
      <section className="card dark">
        <div className="card-head">
          <div>
            <h2>Request statistics</h2>
            <p className="dark-muted" style={{marginTop: 4}}>Live feed · {limits.length} active policies</p>
          </div>
          <select className="dark-select" aria-label="Group stats" value={statScope} onChange={e => setStatScope(e.target.value)}>
            <option value="services">By service</option>
            <option value="vendors">By vendor</option>
          </select>
        </div>
        <div className="stats-body">
          <div className="stats-kpi">
            <span className="stats-label">Requests</span>
            <span className="stats-big">{events.length.toLocaleString()}</span>
            <span className="dark-muted">{cached} cache hits</span>
          </div>
          <div className="ghost-bars">
            {barGroups.map(b => {
              const mPct = (b.mint / maxBar) * 100
              const lPct = (b.lav / maxBar) * 100
              return <div key={b.name} className="gbar-col" title={`${b.name}: ${b.mint} ok/cache, ${b.lav} limited/obs`}>
                <span className="gbar-name">{b.name} / {b.total}</span>
                <div className="gbar-track hatch-dark">
                  {b.mint > 0 && <div className="gbar-seg mint" style={{height: `${mPct}%`}}/>}
                  {b.lav > 0 && <div className="gbar-seg lavender" style={{height: `${lPct}%`}}/>}
                </div>
              </div>
            })}
          </div>
        </div>
        <div className="bar-key">Forwarded or cached <span>Other outcomes</span></div>
      </section>

      <section className="card">
        <div className="card-head">
          <div className="card-head-left">
            <span className="circ-badge dark" aria-hidden="true">⇄</span>
            <div>
              <h2>Recent requests</h2>
              <p className="muted">{index ? <button className="resume" onClick={() => setCursor(null)}>Resume live feed</button> : 'Latest proxy activity'}</p>
            </div>
          </div>
          <div className="form-row">
            <button className="icon-circle" aria-label="Older request" disabled={events.length < 2} onClick={() => cycle(1)}>&larr;</button>
            <button className="icon-circle" aria-label="Newer request" disabled={events.length < 2} onClick={() => cycle(-1)}>&rarr;</button>
          </div>
        </div>
        <div className="pill-rows">
          {!recentFeed.length && <div className="empty-row">No requests recorded yet.</div>}
          {recentFeed.map(e => {
            const b = decisionBadge(e.outcome)
            return <button key={e.id} type="button" className="pill-row" title={`Filter Traffic by ${e.vendor}`}
              onClick={() => onOpenTraffic(e.vendor || 'all')}>
              <div className="pill-row-main">
                <span className={'tag ' + b.cls}>{b.label}</span>
                <b>{e.vendor} / {e.service ?? '—'}</b>
                <span className="ep">{e.endpoint}</span>
              </div>
              <span className="muted mono">{e.status_code} · {e.latency_ms}ms</span>
            </button>
          })}
        </div>
      </section>
      <section className="card">
        <div className="card-head">
          <h2>{chosen ? `Quota · ${chosen.vendor}` : 'Quota usage'}</h2>
          <div className="form-row" style={{gap: 6}}>
            <button type="button" className="icon-circle" aria-label="Previous vendor" onClick={() => stepGauge(-1)}>←</button>
            <button type="button" className="icon-circle" aria-label="Next vendor" onClick={() => stepGauge(1)}>→</button>
          </div>
        </div>
        <div className="mint-gauge-tile">
          <div className="card-head">
            <button type="button" className="circ-badge white" title={`Inspect requests for ${chosen?.vendor ?? 'all'}`}
              aria-label={`Inspect requests for ${chosen?.vendor ?? 'all'}`}
              onClick={() => onOpenTraffic(chosen?.vendor || 'all')}>↗</button>
            <div className="form-row" style={{gap: 6}}>
              <span className="tag" style={{background: '#1c1e1d', color: '#f4f6f4'}}>{chosen?.mode ?? '—'}</span>
              {chosen?.needs_attention && <span className="tag alert">100% ALERT</span>}
            </div>
          </div>
          <div className="gauge-layout">
            <div className="gauge-side">
              <div className="gauge-side-pct">{chosenPct == null ? 'No quota' : chosenPct > 0 && chosenPct < 0.01 ? '<0.01%' : Number(chosenPct.toFixed(2)) + '%'}</div>
              {chosenPct != null && gaugeThresholds.length > 0 && <div className="gauge-side-sub">Thresholds · {gaugeThresholds.map(t => t + '%').join(' / ')}</div>}
              <div className="gauge-side-sub">Saved: {money(chosen?.total_saved_usd)}</div>
              <div className="gauge-side-sub">On limit: {chosen?.on_limit_mode ?? '—'}</div>
            </div>
            <ArcGauge
              pct={chosenPct}
              centerBig={chosen?.used?.toLocaleString() ?? '-'}
              centerSub={chosen?.quota ? 'of ' + chosen.quota.toLocaleString() + ' / ' + chosen.window : 'No request quota'}
              thresholds={gaugeThresholds}
            />
          </div>
        </div>
      </section>

      <section className="card bright">
        <div className="forecast-split">
          <div style={{display: 'flex', flexDirection: 'column', gap: 14}}>
            <div className="card-head-left">
              <span className="circ-badge mint" aria-hidden="true">↗</span>
              <h2>Rule<br/>timeline</h2>
            </div>
            <div className="node-timeline">
              <div className="tl-step active">
                <span className="tl-node"/>
                <div>
                  <div className="tl-title">{chosen?.vendor ?? 'Waiting for policy'}</div>
                  <div className="tl-desc">{chosen ? chosen.mode : 'Waiting for policy data'}</div>
                </div>
              </div>
              {(chosen?.rules ?? []).map((r, i) => {
                const isCrit = (r.threshold_pct ?? 0) >= 95
                const cls = r.active ? (isCrit ? 'crit' : 'warn') : ''
                return <div key={i} className={'tl-step ' + cls}>
                  <span className="tl-node"/>
                  <div>
                    <div className="tl-title">{r.threshold_pct ?? '—'}% · {r.action}</div>
                    <div className="tl-desc">{r.active ? 'ACTIVE — ' : 'Standby — '}{
                      r.action === 'enable_cache' ? `${chosen.cache_hits} HITs (${money(chosen.saved_by_cache_usd)})`
                      : r.action === 'shed' ? `${chosen.shed_count} paused (${money(chosen.saved_by_shed_usd)})`
                      : r.when
                    }</div>
                  </div>
                </div>
              })}
              {chosen?.quota > 0 && <div className={'tl-step ' + (chosen?.on_limit_active ? 'crit' : '')}>
                <span className="tl-node"/>
                <div>
                  <div className="tl-title">100% · {chosen?.on_limit_mode ?? 'limit'}</div>
                  <div className="tl-desc">{chosen?.on_limit_active ? 'ACTIVE — ' : 'Standby — '}{(chosen?.blocked_count ?? 0) + (chosen?.deferred_count ?? 0)} stopped ({money(chosen?.saved_by_limit_usd)})</div>
                </div>
              </div>}
            </div>
          </div>

          <div className="tile-stack">
            <div className="color-tile mint">
              <div className="tile-top"><span>Cache hit rate</span><span>{cached} hits</span></div>
              <div className="tile-val">{events.length ? hitRate.toFixed(1) + '%' : '-'}</div>
              <div className="tile-sub">Across {events.length} recent requests</div>
              <div className="h-hatch-bar" title="Share served from cache">
                <div className="h-hatch-fill hatch-light" style={{width: hitRate + '%'}}/>
              </div>
            </div>
            <div className="color-tile lavender">
              <div className="tile-top"><span>Policy coverage</span><span>{limits.length} policies</span></div>
              <div className="tile-val">{enforceCount} enforced</div>
              <div className="tile-sub">{limits.length - enforceCount} observe · requests/min</div>
              <MiniSpark events={events}/>
              <span className="tile-sub">{events.length ? '8 min to ' + shortTime(events[0].ts) + ' UTC' : 'Waiting for requests'}</span>
            </div>
          </div>
        </div>
      </section>
    </div>

    {/* Compact Quota Outlook Card (required heading visible immediately) */}
    <section className="card">
      <div className="card-head">
        <h2>Quota outlook</h2>
        <div className="seg-pills" role="group" aria-label="Quota view">
          {[['outlook', 'Forecast & Savings'], ['reconcile', 'Reconciliation'], ['meters', 'Meters']].map(([k, lbl]) =>
            <button key={k} type="button" aria-pressed={sub === k} className={sub === k ? 'on' : ''} onClick={() => setSub(k)}>{lbl}</button>)}
        </div>
      </div>
      {sub === 'outlook' && <Table
        head={['Vendor','Usage','Mode','On limit','HITs','Shed','Stopped','Saved','Req/d','Time left','Range']}
        empty="No active policies."
        rows={(limits ?? []).map(x => {
          const f = forecasts.find(fc => fc.vendor === x.vendor)
          return <tr key={x.vendor} className={'clickable' + (chosen?.vendor === x.vendor ? ' sel' : '')}
            title={`Inspect ${x.vendor} in gauge & timeline above`}
            onClick={() => setGaugeVendor(x.vendor)}>
            <td><b>{x.vendor}</b>{x.needs_attention && <> <span className="tag alert">100%</span></>}</td>
            <td>{x.quota != null ? <><span className="bar"><i className={x.pct >= 95 ? 'crit' : x.pct >= 80 ? 'warn' : ''} style={{width: Math.min(100, x.pct ?? 0) + '%'}}/><b/></span>{x.used}/{x.quota}</> : x.used}</td>
            <td><span className={'tag ' + (x.mode === 'enforce' ? 'ok' : 'quiet obs')}>{x.mode}</span></td>
            <td>{x.on_limit_mode}</td>
            <td className="num-col">{x.cache_hits}</td>
            <td className="num-col">{x.shed_count}</td>
            <td className="num-col">{x.blocked_count + x.deferred_count}</td>
            <td className="num-col"><b>{money(x.total_saved_usd)}</b></td>
            <td className="num-col">{f?.requests_per_day?.toFixed(1) ?? '—'}</td>
            <td>{f ? (f.days_to_limit == null ? f.status.replaceAll('_', ' ') : days(f.days_to_limit)) : '—'}</td>
            <td>{f ? `${days(f.earliest_days)}–${days(f.latest_days)}` : '—'}</td>
          </tr>
        })}/>}
      {sub === 'reconcile' && <Table
        head={['Vendor','Vendor limit','Remaining','Used (vendor)','Used (proxy)','Vendor delta','Proxy delta','Gap']}
        empty="No vendor rate-limit headers observed yet."
        rows={forecasts.filter(f => f.counters).map(f => {
          const c = f.counters
          const gap = c.vendor_delta != null && c.proxy_delta != null ? c.vendor_delta - c.proxy_delta : null
          return <tr key={f.vendor}><td><b>{f.vendor}</b></td><td>{c.limit}</td><td>{c.remaining}</td>
            <td>{c.limit - c.remaining}</td><td>{c.proxy_used}</td><td>{show(c.vendor_delta)}</td>
            <td>{show(c.proxy_delta)}</td><td>{show(gap)}</td></tr>
        })}/>}
      {sub === 'meters' && <div>
        <div className="form-row" style={{marginBottom: 12}}>
          <select value={chosenMeter} onChange={e => setMeterVendor(e.target.value)}>
            {vendors.map(v => <option key={v} value={v}>{v}</option>)}
          </select>
        </div>
        {meterData && <div className="kv-grid">
          {Object.entries(meterData).filter(([, v]) => typeof v !== 'object').map(([k, v]) =>
            <div key={k} className="kv"><div className="kv-k">{k.replaceAll('_', ' ')}</div><div className="kv-v">{show(v)}</div></div>)}
        </div>}
      </div>}
    </section>
  </>
}

/* ---- Traffic Visual Analytics (exact dark card + mint/lavender KPIs) ---- */
function TrafficLineChart({events}) {
  const [mode, setMode] = useState('volume')
  const [hover, setHover] = useState(null)
  const chron = useMemo(() => [...events].reverse(), [events])
  const card = React.useRef(null)
  const [W, setWidth] = useState(600)
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(210, Math.floor(entry.contentRect.width))))
    observer.observe(card.current)
    return () => observer.disconnect()
  }, [])
  const H = 246, PL = mode === 'latency' ? 62 : 36, PR = 14, PT = 14, PB = 28
  const iw = W - PL - PR, ih = H - PT - PB

  const bucketData = useMemo(() => {
    if (!chron.length) return {buckets: [], stepSec: 60}
    const times = chron.map(e => Date.parse(e.ts) || 0).filter(Boolean)
    const minT = Math.min(...times), maxT = Math.max(...times)
    const spanSec = Math.max(1, (maxT - minT) / 1000)
    const stepSec = BUCKET_OPTIONS.find(s => spanSec / s <= 18) ?? Math.ceil(spanSec / 86400 / 18) * 86400
    const stepMs = stepSec * 1000
    const map = new Map()
    for (const e of chron) {
      const t = Date.parse(e.ts) || minT
      const b = Math.floor(t / stepMs) * stepMs
      if (!map.has(b)) map.set(b, {t: b, label: fmtBucket(b, stepSec), total: 0, fwd: 0, cache: 0, shed: 0, block: 0, defer: 0, obs: 0})
      const row = map.get(b)
      row.total += 1
      row[decisionKey(e.outcome)] += 1
    }
    const arr = []
    for (let t = Math.min(...map.keys()); t <= maxT; t += stepMs) {
      const row = map.get(t) ?? {t, total: 0, fwd: 0, cache: 0, shed: 0, block: 0, defer: 0, obs: 0}
      const date = new Date(t).toISOString().slice(5,10)
      row.label = stepSec >= 86400 ? date : (spanSec >= 86400 ? date + ' ' : '') + fmtBucket(t, stepSec)
      arr.push(row)
    }
    return {buckets: arr, stepSec}
  }, [chron])

  const renderVolume = () => {
    const {buckets} = bucketData
    if (!buckets.length) return <div className="empty-row" style={{padding: 60, color: '#98a19b'}}>No matching traffic to chart.</div>
    const maxY = Math.max(4, Math.ceil(Math.max(...buckets.map(b => b.total)) * 1.15))
    const xAt = i => PL + (buckets.length === 1 ? iw / 2 : (i / (buckets.length - 1)) * iw)
    const yAt = v => PT + ih - (v / maxY) * ih
    const linePath = key => buckets.map((b, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yAt(b[key]).toFixed(1)}`).join(' ')
    const yTicks = [0, 0.25, 0.5, 0.75, 1].map(f => Math.round(maxY * f))
    const activeKeys = Object.keys(SERIES_META).filter(k => k === 'total' || buckets.some(b => b[k] > 0))
    const labels = Math.min(buckets.length, Math.max(2, Math.floor(iw / (buckets[0].label.length * 9 + 20))))
    const ticks = new Set(Array.from({length: labels}, (_, i) => Math.round(i * (buckets.length - 1) / Math.max(1, labels - 1))))
    const band = iw / Math.max(1, buckets.length - 1)
    const hov = hover != null && buckets[hover] ? buckets[hover] : null

    return <>
      <div className="chart-wrap">
        {hov && <div className="chart-tip">
          <div>{hov.label} UTC · {hov.total} total</div>
          <div>Fwd {hov.fwd} · HIT {hov.cache} · Shed {hov.shed} · Stop {hov.block + hov.defer}</div>
        </div>}
        <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} onMouseLeave={() => setHover(null)}>
          {yTicks.map((t, idx) => <g key={idx}>
            <line x1={PL} y1={yAt(t)} x2={W - PR} y2={yAt(t)} stroke="rgba(255,255,255,0.09)" strokeWidth="1"/>
            <text x={PL - 7} y={yAt(t) + 3.5} textAnchor="end" fontSize="10" fill="#98a19b">{t}</text>
          </g>)}
          {activeKeys.map(k => <path key={k} d={linePath(k)} fill="none"
            stroke={SERIES_META[k].color} strokeWidth={k === 'total' ? 2.4 : 1.9} strokeLinecap="round" strokeLinejoin="round"/>)}
          {buckets.map((b, i) => <g key={b.t} onMouseEnter={() => setHover(i)}>
            <rect x={Math.max(PL, xAt(i) - band / 2)} y={PT} width={buckets.length > 1 && (i === 0 || i === buckets.length - 1) ? band / 2 : band} height={ih} fill="transparent"/>
            {hover === i && <line x1={xAt(i)} y1={PT} x2={xAt(i)} y2={PT + ih} stroke="rgba(159,247,163,0.45)" strokeDasharray="3 3"/>}
            {activeKeys.map(k => (b[k] > 0 || hover === i) && <circle key={k} cx={xAt(i)} cy={yAt(b[k])}
              r={hover === i ? 4.5 : (k === 'total' ? 3 : 2.3)} fill={SERIES_META[k].color} stroke="#1c1e1d" strokeWidth="1"/>)}
          </g>)}
          {buckets.map((b, i) => ticks.has(i) && (
            <text key={'x' + b.t} x={xAt(i)} y={H - 8} textAnchor={buckets.length === 1 ? 'middle' : i === buckets.length - 1 ? 'end' : (i === 0 ? 'start' : 'middle')} fontSize="10" fill="#98a19b">{b.label}</text>
          ))}
        </svg>
      </div>
      <div className="chart-legend">
        {activeKeys.map(k => <span key={k}><i style={{background: SERIES_META[k].color}}/>{SERIES_META[k].label}</span>)}
        <span style={{marginLeft: 'auto'}}>{bucketData.stepSec < 60 ? bucketData.stepSec + 's' : (bucketData.stepSec / 60) + 'm'} buckets</span>
      </div>
    </>
  }

  const renderLatency = () => {
    const pts = chron.slice(-80)
    if (!pts.length) return <div className="empty-row" style={{padding: 60, color: '#98a19b'}}>No matching traffic to chart.</div>
    const lats = pts.map(e => Number(e.latency_ms) || 0)
    const maxY = Math.max(50, Math.ceil(Math.max(...lats) * 1.15))
    const p50 = percentile(lats, 0.5)
    const xAt = i => PL + (pts.length === 1 ? iw / 2 : (i / (pts.length - 1)) * iw)
    const yAt = v => PT + ih - (v / maxY) * ih
    const dPath = pts.map((e, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yAt(Number(e.latency_ms) || 0).toFixed(1)}`).join(' ')
    const yTicks = [0, 0.25, 0.5, 0.75, 1].map(f => Math.round(maxY * f))
    const hov = hover != null && pts[hover] ? pts[hover] : null

    return <>
      <div className="chart-wrap">
        {hov && <div className="chart-tip">
          <div>{hov.vendor} · {hov.service}</div>
          <div>{hov.endpoint} · {hov.latency_ms} ms · HTTP {hov.status_code}</div>
        </div>}
        <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} onMouseLeave={() => setHover(null)}>
          {yTicks.map((t, idx) => <g key={idx}>
            <line x1={PL} y1={yAt(t)} x2={W - PR} y2={yAt(t)} stroke="rgba(255,255,255,0.09)" strokeWidth="1"/>
            <text x={PL - 7} y={yAt(t) + 3.5} textAnchor="end" fontSize="10" fill="#98a19b">{t}ms</text>
          </g>)}
          <line x1={PL} y1={yAt(p50)} x2={W - PR} y2={yAt(p50)} stroke="#9ff7a3" strokeWidth="1.3" strokeDasharray="4 4"/>
          <text x={W - PR} y={Math.max(PT + 9, yAt(p50) - 4)} textAnchor="end" fontSize="10" fill="#9ff7a3">p50 {p50}ms</text>
          <path d={dPath} fill="none" stroke="#b6a6ff" strokeWidth="1.9" strokeLinejoin="round"/>
          {pts.map((e, i) => {
            const k = decisionKey(e.outcome)
            return <circle key={e.id} cx={xAt(i)} cy={yAt(Number(e.latency_ms) || 0)}
              r={hover === i ? 5 : 3.2} fill={SERIES_META[k].color} stroke="#1c1e1d" strokeWidth="1"
              onMouseEnter={() => setHover(i)}/>
          })}
          {pts.length >= 2 && <>
            <text x={PL} y={H - 8} fontSize="10" fill="#98a19b">{shortTime(pts[0].ts)}</text>
            <text x={W - PR} y={H - 8} textAnchor="end" fontSize="10" fill="#98a19b">{shortTime(pts[pts.length - 1].ts)}</text>
          </>}
        </svg>
      </div>
      <div className="chart-legend">
        <span>Dashed line · p50</span>
        {[...new Set(pts.map(e => decisionKey(e.outcome)))].map(k =>
          <span key={k}><i style={{background: SERIES_META[k].color}}/>{SERIES_META[k].label}</span>)}
        <span style={{marginLeft: 'auto'}}>Last {pts.length} requests</span>
      </div>
    </>
  }

  return <section ref={card} className="card dark">
    <div className="card-head">
      <h2>{mode === 'volume' ? 'Request & decision timeline' : 'Latency by request'}</h2>
      <div className="seg-pills dark" role="group" aria-label="Chart mode">
        <button type="button" aria-pressed={mode === 'volume'} className={mode === 'volume' ? 'on' : ''} onClick={() => { setMode('volume'); setHover(null) }}>Volume</button>
        <button type="button" aria-pressed={mode === 'latency'} className={mode === 'latency' ? 'on' : ''} onClick={() => { setMode('latency'); setHover(null) }}>Latency</button>
      </div>
    </div>
    {mode === 'volume' ? renderVolume() : renderLatency()}
  </section>
}

function TrafficBreakdown({events, selected, onSelect}) {
  const [group, setGroup] = useState('service')
  const rows = useMemo(() => {
    const map = new Map()
    for (const e of events) {
      const k = (group === 'service' ? e.service : e.vendor) || 'unknown'
      if (!map.has(k)) map.set(k, {name: k, total: 0, fwd: 0, cache: 0, shed: 0, block: 0, defer: 0, obs: 0})
      const r = map.get(k)
      r.total += 1
      r[decisionKey(e.outcome)] += 1
    }
    return [...map.values()].sort((a, b) => b.total - a.total).slice(0, 7)
  }, [events, group])
  const maxTotal = Math.max(1, ...rows.map(r => r.total))
  const parts = ['fwd', 'cache', 'shed', 'block', 'defer', 'obs']

  return <section className="card">
    <div className="card-head">
      <div>
        <h2>Decision breakdown</h2>
        <p className="muted" style={{marginTop: 2}}>Click a bar to filter the event log</p>
      </div>
      <div className="seg-pills" role="group" aria-label="Group breakdown">
        <button type="button" aria-pressed={group === 'service'} className={group === 'service' ? 'on' : ''} onClick={() => setGroup('service')}>Service</button>
        <button type="button" aria-pressed={group === 'vendor'} className={group === 'vendor' ? 'on' : ''} onClick={() => setGroup('vendor')}>Vendor</button>
      </div>
    </div>
    {!rows.length ? <div className="empty-row">No traffic yet.</div> : <div className="hbar-list">
      {rows.map(r => {
        const isSel = selected?.group === group && selected?.name === r.name
        return <button key={r.name} type="button" className={'hbar-row' + (isSel ? ' sel' : '')}
          aria-pressed={isSel} onClick={() => onSelect(isSel ? null : {group, name: r.name})}>
          <div className="hbar-top">
            <b>{r.name}</b>
            <span className="muted">{r.total} ({r.cache ? `${r.cache} HIT · ` : ''}{r.shed ? `${r.shed} shed · ` : ''}{r.block ? `${r.block} stop · ` : ''}{r.fwd} fwd)</span>
          </div>
          <div className="hbar-track">
            {parts.map(p => r[p] > 0 && <i key={p} style={{width: `${(r[p] / maxTotal) * 100}%`, background: BAR_COLORS[p]}} title={`${SERIES_META[p].label}: ${r[p]}`}/>)}
          </div>
        </button>
      })}
    </div>}
  </section>
}

function Feed({events, failed, initialVendor = 'all'}) {
  const [vendor, setVendor] = useState(initialVendor)
  const [badge, setBadge] = useState('all')
  const [q, setQ] = useState('')
  const [barSel, setBarSel] = useState(null)
  useEffect(() => { setVendor(initialVendor) }, [initialVendor])
  const vendors = useMemo(() => [...new Set(events.map(e => e.vendor).filter(Boolean))].sort(), [events])
  const baseFiltered = events.filter(e => {
    if (vendor !== 'all' && e.vendor !== vendor) return false
    if (badge !== 'all' && decisionBadge(e.outcome).label !== badge) return false
    if (q && !`${e.service} ${e.endpoint} ${e.vendor} ${e.outcome}`.toLowerCase().includes(q.toLowerCase())) return false
    return true
  })
  const filtered = barSel
    ? baseFiltered.filter(e => ((barSel.group === 'service' ? e.service : e.vendor) || 'unknown') === barSel.name)
    : baseFiltered
  const lats = filtered.map(e => Number(e.latency_ms) || 0)
  const errCount = filtered.filter(e => (e.status_code ?? 0) >= 400).length
  const errPct = filtered.length ? ((errCount / filtered.length) * 100).toFixed(1) : '0.0'
  const avoided = filtered.filter(e => ['cache', 'shed', 'block', 'defer'].includes(decisionKey(e.outcome))).length

  return <>
    <div className="tile-grid-4">
      <div className="color-tile dark"><div className="tile-top"><span>Requests shown</span></div><div className="tile-val">{filtered.length}</div><div className="tile-sub">live 1s stream</div></div>
      <div className="color-tile mint"><div className="tile-top"><span>Avoided upstream</span></div><div className="tile-val">{avoided}</div><div className="tile-sub">cache, shed & limit rules</div></div>
      <div className="color-tile lavender"><div className="tile-top"><span>Latency p50</span></div><div className="tile-val">{percentile(lats, 0.5)} ms</div><div className="tile-sub">p95: {percentile(lats, 0.95)} ms</div></div>
      <div className="color-tile light"><div className="tile-top"><span>Non-2xx / limited</span></div><div className="tile-val">{errPct}%</div><div className="tile-sub">{errCount} responses ≥ 400</div></div>
    </div>

    <div className="traffic-bento">
      <TrafficLineChart events={filtered}/>
      <TrafficBreakdown events={baseFiltered} selected={barSel} onSelect={setBarSel}/>
    </div>

    <section className="card">
      <div className="card-head">
        <h2>Event log ({filtered.length})</h2>
        <div className="form-row">
          <input placeholder="Search service or path" value={q} onChange={e => setQ(e.target.value)} style={{width: 190}}/>
          <select value={vendor} onChange={e => setVendor(e.target.value)}>
            <option value="all">All vendors</option>
            {vendors.map(v => <option key={v} value={v}>{v}</option>)}
          </select>
          <select value={badge} onChange={e => setBadge(e.target.value)}>
            {['all','Forwarded','CACHE HIT','SHED','APPROVAL','BLOCKED','DEFERRED','Observed'].map(b =>
              <option key={b} value={b}>{b === 'all' ? 'All decisions' : b}</option>)}
          </select>
        </div>
      </div>
      {failed && <div className="error-banner">Feed unavailable. Retrying.</div>}
      <Table scrollClass="" head={['Time','Vendor','Service','Team','Env','Request','Status','ms','Decision']}
        empty="No requests yet."
        rows={filtered.map(e => {
          const b = decisionBadge(e.outcome)
          return <tr key={e.id}>
            <td className="mono">{shortTime(e.ts)}</td>
            <td><b>{show(e.vendor)}</b></td>
            <td>{show(e.service)}</td>
            <td>{show(e.team)}</td>
            <td>{show(e.env)}</td>
            <td className="mono">{e.method} {e.endpoint}</td>
            <td className="num-col">{e.status_code}</td>
            <td className="num-col">{e.latency_ms}</td>
            <td title={e.outcome}><span className={'tag ' + b.cls}>{b.label}</span></td>
          </tr>
        })}/>
    </section>
  </>
}

/* ---- Policies: Master-Detail + Collapsible Dark Onboarding Card ---- */
function OnboardDrawer({onCompiled, onClose}) {
  const [vform, setVform] = useState({slug: '', base_url: 'https://', auth_style: 'none', auth_name: '', api_key: ''})
  const [vmsg, setVmsg] = useState('')
  const [cform, setCform] = useState({vendor_slug: '', base_url: 'https://', criticality: 'standard', mode: 'url', source_url: '', source_text: ''})
  const [pdf, setPdf] = useState(null)
  const [cmsg, setCmsg] = useState('')
  const [busy, setBusy] = useState(false)

  const registerVendor = async e => {
    e.preventDefault()
    setVmsg('Registering…')
    try {
      const payload = {slug: vform.slug.trim(), base_url: vform.base_url.trim(), auth_style: vform.auth_style}
      if (vform.auth_name.trim()) payload.auth_name = vform.auth_name.trim()
      if (vform.api_key) payload.api_key = vform.api_key
      await api('vendors', 'POST', payload)
      setVmsg('Registered: ' + payload.slug)
      setVform({slug: '', base_url: 'https://', auth_style: 'none', auth_name: '', api_key: ''})
    } catch (err) { setVmsg(err.message) }
  }

  const compileDraft = async e => {
    e.preventDefault()
    setBusy(true); setCmsg('Compiling draft with Groq (offline LLM)…')
    try {
      const slug = cform.vendor_slug.trim(), base = cform.base_url.trim()
      let draft
      if (cform.mode === 'pdf') {
        if (!pdf) throw Error('Choose a PDF file first.')
        const q = new URLSearchParams({vendor_slug: slug, base_url: base, criticality: cform.criticality})
        draft = await apiPdf('licenses/compile-pdf?' + q.toString(), pdf)
      } else {
        const payload = {vendor_slug: slug, base_url: base, criticality: cform.criticality}
        if (cform.mode === 'url') payload.source_url = cform.source_url.trim()
        else payload.source_text = cform.source_text
        draft = await api('licenses/compile', 'POST', payload)
      }
      setCmsg(`Draft #${draft.id} created for ${draft.vendor}.`)
      setPdf(null)
      onCompiled(draft.id)
    } catch (err) { setCmsg(err.message) }
    finally { setBusy(false) }
  }

  return <section className="card dark">
    <div className="card-head">
      <div className="card-head-left">
        <span className="circ-badge mint" aria-hidden="true">+</span>
        <div>
          <h2>Onboard vendor & compile policy (LLM)</h2>
          <p className="dark-muted">Groq extracts a draft off the live path; a human approves before activation.</p>
        </div>
      </div>
      <button type="button" className="dark-outline sm" onClick={onClose}>Close</button>
    </div>
    <div className="onboard-grid">
      <form className="form-stack" onSubmit={compileDraft}>
        <div className="subhead" style={{color: '#9ff7a3'}}>1. Compile policy draft</div>
        <div className="form-row">
          <input required placeholder="vendor slug" value={cform.vendor_slug} onChange={e => setCform({...cform, vendor_slug: e.target.value})}/>
          <input required placeholder="https://api.example.com" value={cform.base_url} onChange={e => setCform({...cform, base_url: e.target.value})} style={{flex: 1}}/>
        </div>
        <div className="form-row">
          <select value={cform.criticality} onChange={e => setCform({...cform, criticality: e.target.value})}>
            {['standard','critical','optional'].map(x => <option key={x}>{x}</option>)}</select>
          <select value={cform.mode} onChange={e => setCform({...cform, mode: e.target.value})}>
            <option value="url">Terms URL (HTTPS)</option>
            <option value="pdf">Upload PDF</option>
            <option value="text">Paste text</option>
          </select>
        </div>
        {cform.mode === 'url' && <input required type="url" placeholder="https://vendor.example/terms" value={cform.source_url} onChange={e => setCform({...cform, source_url: e.target.value})}/>}
        {cform.mode === 'pdf' && <input type="file" accept="application/pdf,.pdf" onChange={e => setPdf(e.target.files?.[0] ?? null)} style={{color: '#f4f6f4'}}/>}
        {cform.mode === 'text' && <textarea rows="3" required placeholder="Paste vendor terms or pricing text" value={cform.source_text} onChange={e => setCform({...cform, source_text: e.target.value})}/>}
        <div className="form-row"><button type="submit" className="mint" disabled={busy}>{busy ? 'Compiling…' : 'Compile draft'}</button>{cmsg && <span className="dark-muted" role="status">{cmsg}</span>}</div>
      </form>
      <form className="form-stack" onSubmit={registerVendor}>
        <div className="subhead" style={{color: '#b6a6ff'}}>2. Register vendor in vault</div>
        <div className="form-row">
          <input required placeholder="vendor slug" value={vform.slug} onChange={e => setVform({...vform, slug: e.target.value})}/>
          <input required placeholder="https://api.example.com" value={vform.base_url} onChange={e => setVform({...vform, base_url: e.target.value})} style={{flex: 1}}/>
        </div>
        <div className="form-row">
          <select value={vform.auth_style} onChange={e => setVform({...vform, auth_style: e.target.value})}>
            {['none','bearer','header','query'].map(x => <option key={x}>{x}</option>)}</select>
          {['header','query'].includes(vform.auth_style) && <input placeholder="header/param name" value={vform.auth_name} onChange={e => setVform({...vform, auth_name: e.target.value})}/>}
          {vform.auth_style !== 'none' && <input type="password" autoComplete="off" placeholder="API key (encrypted)" value={vform.api_key} onChange={e => setVform({...vform, api_key: e.target.value})}/>}
        </div>
        <div className="form-row"><button type="submit" className="lavender">Register vendor</button>{vmsg && <span className="dark-muted" role="status">{vmsg}</span>}</div>
      </form>
    </div>
  </section>
}

function Review({id, role, onChange}) {
  const [v, error, load] = useLoad('licenses/' + id + '/review')
  const [msg, setMsg] = useState('')
  const [reason, setReason] = useState('')
  const [lb, setLb] = useState({mode: 'allow_overage', reason: '', overage_cap_pct: ''})
  const [ov, setOv] = useState({mode: 'allow_overage', minutes: 60, reason: ''})
  const [wi, setWi] = useState(null)
  const [impact] = useLoad('impact/' + (v?.vendor ?? 'none'), 10000)
  if (!v) return <section className="card"><div className="empty-row">{error || 'Loading policy…'}</div></section>
  const reviewer = RANK[role] >= RANK.reviewer, admin = role === 'admin'
  const act = (path, method = 'POST', body) => api('licenses/' + id + path, method, body)
    .then(() => { setMsg('Done.'); load(); onChange() }).catch(e => setMsg(e.message))
  const warnings = v.issues.filter(i => i.severity !== 'error').map(i => i.code + '@' + i.path)

  return <section className="card bright">
    <div className="card-head">
      <div>
        <h2>{v.vendor} v{v.version} · {v.status}{v.activation_mode ? ' · ' + v.activation_mode : ''}</h2>
        <p className="muted" style={{marginTop: 4}}>Source: {v.source_url ?? 'pasted text'} · created by {v.created_by}{v.approved_by ? ' · approved by ' + v.approved_by : ''}</p>
      </div>
      {msg && <span role="status" className="tag ok">{msg}</span>}
    </div>

    <div className="form-row">
      {reviewer && ['draft', 'changes_requested'].includes(v.status) &&
        <button className="mint" onClick={() => act('/submit')}>Submit for review</button>}
      {reviewer && v.status === 'in_review' &&
        <button className="mint" onClick={() => act('/approve', 'POST', {acknowledge_warnings: warnings})}>
          Approve{warnings.length ? ` (${warnings.length} warnings)` : ''}</button>}
      {admin && v.status === 'approved' && <>
        <button className="secondary" onClick={() => act('/activate', 'POST', {mode: 'observe'})}>Activate in observe mode</button>
        <button className="mint" onClick={() => act('/activate', 'POST', {mode: 'enforce'})}>Activate and enforce</button></>}
      {admin && v.status === 'active' &&
        <button className="secondary" onClick={() => act('/mode', 'POST', {mode: v.activation_mode === 'enforce' ? 'observe' : 'enforce'})}>
          Switch to {v.activation_mode === 'enforce' ? 'observe' : 'enforce'}</button>}
      {admin && <button className="ghost sm" onClick={() => act('/re-extract', 'POST', {})}>Re-run extraction</button>}
    </div>

    {reviewer && ['in_review', 'approved'].includes(v.status) && <div className="form-row">
      <input placeholder="Reason" value={reason} onChange={e => setReason(e.target.value)}/>
      <button className="secondary sm" onClick={() => act('/request-changes', 'POST', {reason})}>Request changes</button>
      <button className="danger sm" onClick={() => act('/reject', 'POST', {reason})}>Reject</button>
    </div>}

    <div className="bento-top" style={{gridTemplateColumns: 'repeat(2, minmax(0, 1fr))'}}>
      <div className={`color-tile ${v.issues.some(i => i.severity === 'error') ? 'crit' : v.issues.length ? 'warn' : 'mint'}`}>
        <div className="subhead" style={{color: 'inherit'}}>Validator</div>
        {v.issues.length ? <ul className="issue-list">{v.issues.map((i, n) =>
          <li key={n}><b>{i.code}</b> ({i.severity}) at <span className="mono">{i.path}</span>: {i.message}</li>)}</ul>
          : <div className="tile-val" style={{fontSize: 20}}>Clean</div>}
        {!!v.low_confidence_unconfirmed.length && <div style={{marginTop: 6}}>
          <p role="alert" style={{marginBottom: 6}}>Needs confirmation: {v.low_confidence_unconfirmed.join(', ')}</p>
          {reviewer && <button className="sm" onClick={() => act('/confirm', 'POST', {fields: v.low_confidence_unconfirmed})}>Confirm these values</button>}
        </div>}
      </div>
      <div className="color-tile lavender">
        <div className="subhead" style={{color: '#241957'}}>What-if replay (24h)</div>
        <div className="form-row">
          <button className="sm" onClick={() => api('licenses/' + id + '/what-if').then(setWi).catch(e => setMsg(e.message))}>Run replay</button>
          {wi && <span><b>{wi.requests}</b> reqs · allow {wi.would_allow} · would refuse {wi.would_refuse}</span>}
        </div>
        {wi && <p style={{fontSize: 12, opacity: 0.85}}>Changed: {wi.decisions_that_change}. Not simulated: {wi.not_simulated.join(', ')}.</p>}
      </div>
    </div>

    {admin && v.status === 'active' && <div className="bento-top" style={{gridTemplateColumns: 'repeat(2, minmax(0, 1fr))'}}>
      <div className="kv">
        <div className="subhead">Limit behavior (100%)</div>
        {impact && <div className="muted" style={{marginBottom: 8}}>{impact.served} served · {impact.refused} refused ({impact.hours}h) · spend ${impact.spend_usd_this_month}</div>}
        <div className="form-row">
          <select value={lb.mode} onChange={e => setLb({...lb, mode: e.target.value})}>
            {['block','allow_overage','degrade','require_approval','alert_only','defer'].map(m => <option key={m}>{m}</option>)}</select>
          <input placeholder="Cap %" value={lb.overage_cap_pct} onChange={e => setLb({...lb, overage_cap_pct: e.target.value})} style={{width: 72}}/>
          <input placeholder="Reason (required)" value={lb.reason} onChange={e => setLb({...lb, reason: e.target.value})} style={{flex: 1, minWidth: 130}}/>
          <button className="sm mint" disabled={!lb.reason} onClick={() => act('/limit-behavior', 'POST', {mode: lb.mode, reason: lb.reason,
            ...(lb.overage_cap_pct ? {overage_cap_pct: Number(lb.overage_cap_pct)} : {})})}>Apply</button>
        </div>
      </div>
      <div className="kv">
        <div className="subhead">Time-boxed override</div>
        <div className="form-row">
          <select value={ov.mode} onChange={e => setOv({...ov, mode: e.target.value})}>
            {['allow_overage','alert','block'].map(m => <option key={m}>{m}</option>)}</select>
          <input type="number" min="1" value={ov.minutes} onChange={e => setOv({...ov, minutes: Number(e.target.value)})} style={{width: 72}}/>
          <input placeholder="Reason" value={ov.reason} onChange={e => setOv({...ov, reason: e.target.value})} style={{flex: 1, minWidth: 110}}/>
          <button className="sm" disabled={!ov.reason} onClick={() => act('/override', 'POST', ov)}>Start</button>
          <button className="secondary sm" onClick={() => act('/override', 'DELETE')}>Clear</button>
        </div>
      </div>
    </div>}

    <div>
      <div className="subhead">Extracted values & citations</div>
      <Table head={['Field','Value','Conf.','Quote']} empty="No extracted fields."
        rows={Object.entries(v.fields).map(([k, m]) => <tr key={k}>
          <td className="mono">{k}</td>
          <td>{show(m?.value ?? k.split('.').reduce((o, p) => o?.[p], v.policy))}</td>
          <td className="num-col">{m?.confidence ?? '—'}</td>
          <td className="quote">{m?.quote ?? m?.note ?? '—'}</td>
        </tr>)}/>
    </div>

    {!!v.diff_against_active?.length && <div>
      <div className="subhead">Changes vs active</div>
      <Table head={['Path','Active','Draft']} empty=""
        rows={v.diff_against_active.map(d => <tr key={d.path}><td className="mono">{d.path}</td><td>{show(d.active)}</td><td>{show(d.draft)}</td></tr>)}/>
    </div>}

    <div>
      <div className="subhead">Decision history</div>
      <Table head={['When','Actor','Decision','Reason']} empty="No decisions yet."
        rows={v.history.map((h, n) => <tr key={n}><td className="mono">{shortTime(h.decided_at)}</td><td>{h.reviewer}</td><td>{h.decision}</td><td>{show(h.reason)}</td></tr>)}/>
    </div>
  </section>
}

function Policies({role}) {
  const reviewer = RANK[role] >= RANK.reviewer
  const admin = role === 'admin'
  const [drafts, , reloadDrafts] = useLoad(reviewer ? 'licenses/drafts' : 'licenses/active')
  const [active, , reloadActive] = useLoad('licenses/active')
  const [open, setOpen] = useState(null)
  const [showOnboard, setShowOnboard] = useState(false)
  const reload = () => { reloadDrafts(); reloadActive() }
  const rows = [...(reviewer ? drafts ?? [] : []), ...(active ?? [])]
  return <div className="form-stack" style={{gap: 16}}>
    {admin && showOnboard && <OnboardDrawer onCompiled={id => { reload(); setOpen(id); setShowOnboard(false) }} onClose={() => setShowOnboard(false)}/>}
    <div className="split-pane">
      <section className="card">
        <div className="card-head">
          <h2>Policies ({rows.length})</h2>
          {admin && <button className="sm mint" onClick={() => setShowOnboard(s => !s)}>{showOnboard ? 'Hide' : '+ Onboard'}</button>}
        </div>
        <div className="policy-list">
          {!rows.length && <div className="empty-row">No policies yet.</div>}
          {rows.map(r => {
            const vendor = r.vendor_slug ?? r.vendor
            return <div key={r.id} className={'policy-item' + (open === r.id ? ' sel' : '')}>
              <div className="policy-item-main">
                <b>{vendor} <span className="muted">v{r.version}</span></b>
                <span className="policy-item-sub">#{r.id} <span className={'tag ' + statusTag(r.status)}>{r.status}</span></span>
              </div>
              {reviewer && <button className="secondary sm" onClick={() => setOpen(open === r.id ? null : r.id)}>{open === r.id ? 'Close' : 'Open'}</button>}
            </div>
          })}
        </div>
      </section>
      <div>
        {open ? <Review id={open} role={role} onChange={reload}/>
          : <section className="card"><div className="empty-row">Select a policy on the left to inspect rules, citations, replay, or limit controls.</div></section>}
      </div>
    </div>
  </div>
}

/* ---- Keys ---- */
function RouteMap({rows, current, pin, openTraffic, network = false}) {
  const [replay, restart] = useState(0)
  const index = rows.findIndex(e => e.id === current.id)
  const forwarded = current.outcome === 'forwarded' && current.vendor
  const scope = rows
  const keyCount = new Set(scope.map(e => e.key_id).filter(id => id != null)).size
  const teams = new Set(scope.filter(e => e.key_id != null && e.team).map(e => e.team)).size
  function branch(side) {
    const left = side === 'in'
    const group = e => left ? JSON.stringify([e.team, e.service, e.key_id, e.env]) : e.vendor
    const groups = new Map()
    for (const e of scope) {
      const id = group(e)
      if (!groups.has(id)) groups.set(id, {event:e, count:0})
      groups.get(id).count++
    }
    const nodes = [...groups.values()].sort((a,b) => b.count - a.count)
    return <div className={'route-branch ' + side}>
      <div className="route-list">{nodes.map(({event:e,count}) =>
        <button key={group(e) ?? 'unknown'} className="route-node"
          aria-pressed={group(e) === group(current)}
          onClick={() => pin(e)}>
          {network ? <>
            <b>{left ? e.service || 'Unknown service' : e.vendor || 'Unresolved'}</b>
            <small>{left ? e.key_tag ? '#' + e.key_id + ' · •••• ' + e.key_tag : 'Unattributed'
              : e.vendor?.startsWith('venue-burst') ? 'Demo API' : Math.round(count * 100 / rows.length) + '% of requests'}</small>
            <span>{count}</span>
          </> : left ? <>
            <div className="route-key"><b>{e.key_id == null ? 'Unattributed' : 'Virtual key #' + e.key_id}</b>
              <small>{e.key_tag ? '•••• ' + e.key_tag : 'No fingerprint'}</small></div>
            <div className="route-team"><b>{e.team || 'Unknown team'}</b>
              <small>{e.service || 'Unknown service'} · {e.env}</small></div>
            <span>{count} calls</span>
          </> : <>
            <small>{e.vendor?.startsWith('venue-burst') ? 'Demo API' : 'Requested API'}</small>
            <b>{e.vendor || 'Unresolved'}</b><small>{count} requests</small>
          </>}
        </button>)}</div>
      <span key={current.id + '-' + replay} aria-hidden="true" className={'route-arrow' + (left || forwarded ? ' moving' : '')}>{network ? '↓' : '↑'}</span>
      <svg aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none">
        {nodes.map(({event:e},i) => {
          const y = (i + .5) * 100 / nodes.length
          const path = left ? 'M0 ' + y + ' C55 ' + y + ' 45 50 100 50' : 'M0 50 C55 50 45 ' + y + ' 100 ' + y
          const active = group(e) === group(current)
          return <g key={group(e) ?? 'unknown'}>
            <path className={active ? 'selected' : ''} d={path}/>
            {active && (left || forwarded) && <path key={current.id + '-' + replay} className="packet" pathLength="100" d={path}/>}
          </g>
        })}
      </svg>
    </div>
  }
  return <>
    <div className="card-head"><h2>{network ? 'All services and APIs' : 'Who uses this API?'}</h2><span>{keyCount} virtual keys · {teams} teams · {scope.length} requests</span></div>
    <div className={network ? 'route-map network' : 'route-map'} aria-label={network ? 'All recent service keys and requested APIs' : 'One requested API and its observed virtual keys and teams'} role="group">
      {branch(network ? 'in' : 'out')}
      <div className="route-hub">
        <small>LicenseGate</small><strong title={current.outcome}>{decisionBadge(current.outcome).label.replace(/^LG_/, '').replaceAll('_', ' ').toLowerCase()}</strong>
        <span>#{current.id} · {current.latency_ms} ms</span>
      </div>
      {branch(network ? 'out' : 'in')}
    </div>
    <div className="form-row">
      <button className="secondary sm" disabled={index < 0 || index >= rows.length-1} onClick={() => pin(rows[index+1])}>Older</button>
      <button className="secondary sm" disabled={index <= 0} onClick={() => pin(rows[index-1])}>Newer</button>
      <button className="sm" onClick={() => {pin(current); restart(n => n+1)}}>{network ? 'Replay network path' : 'Replay path'}</button>
      {current.vendor && <button className="secondary sm" onClick={() => openTraffic(current.vendor)}>View {current.vendor} traffic</button>}
    </div>
    <p className="muted">{network ? 'Select a service or API to trace its latest request across the full feed. Filters above apply only to the first graph.' : 'Select a key to trace its team’s latest request back through LicenseGate.'} Only recorded forwards animate to the API. Counts include cache hits and refusals. Replay sends no requests.</p>
  </>
}

function ProxyDemo({events, failed, openKeys, openTraffic}) {
  const [networkId, setNetworkId] = useState(null)
  const held = events.find(e => e.id === networkId)
  const [keys, error] = useLoad('keys', 5000)
  const [filter, select] = useState('all')
  const [pinned, pin] = useState(null)
  const [vendor, chooseVendor] = useState('')
  const available = events.filter(e => filter === 'all' || String(e.key_id) === filter)
  const vendors = new Map()
  for (const e of available) {
    if (!e.vendor) continue
    if (!vendors.has(e.vendor)) vendors.set(e.vendor, {ids:new Set(), teams:new Set()})
    const item = vendors.get(e.vendor)
    if (e.key_id != null) {
      item.ids.add(e.key_id)
      if (e.team) item.teams.add(e.team)
    }
  }
  const rows = available.filter(e => !vendor || e.vendor === vendor)
  const current = rows.find(e => e.id === pinned?.id) ?? rows[0]
  useEffect(() => { if (pinned && pinned.id !== current?.id) pin(null) }, [current, pinned])
  const keyName = id => id == null ? 'Unattributed' : 'Key #' + id
  return <>
    <section className="card">
      <div className="card-head">
        <h2>Request path</h2>
        <button className="secondary sm" onClick={openKeys}>Manage virtual keys</button>
      </div>
      <p>TableTonight sends a virtual key and service certificate to LicenseGate. The proxy checks the policy and adds vendor credentials only when an upstream call needs them.</p>
      <div className="form-row">
        <select aria-label="Focus API" value={vendor} onChange={e => {chooseVendor(e.target.value); pin(null)}}>
          <option value="">Follow latest API</option>
          {[...vendors].sort((a,b) => b[1].teams.size - a[1].teams.size || a[0].localeCompare(b[0])).map(([name,v]) =>
            <option key={name} value={name}>{name}{name.startsWith('venue-burst') ? ' (demo)' : ''} · {v.ids.size} keys · {v.teams.size} teams</option>)}
          {vendor && !vendors.has(vendor) && <option value={vendor}>{vendor} · no recent events</option>}
        </select>
        <select aria-label="Filter by virtual key" value={filter} onChange={e => {select(e.target.value); chooseVendor(''); pin(null)}}>
          <option value="all">All services and keys</option>
          {(keys ?? []).map(k => <option key={k.id} value={k.id}>#{k.id} · {k.service} · {k.env}{k.is_active ? '' : ' · revoked'}</option>)}
        </select>
        <span role="status">{failed ? 'Feed interrupted' : pinned ? 'Inspecting request #' + pinned.id : 'Following latest request'}</span>
        {pinned && <button className="secondary sm" onClick={() => pin(null)}>Follow latest</button>}
      </div>
      {error && <div role="alert">{error}</div>}
      {current ? <div className="proxy-path">
        <div className="color-tile mint"><span>1 · Calling service</span><strong>{current.service || 'Unknown'}</strong>
          <span>{keyName(current.key_id)} {current.key_tag && '•••• ' + current.key_tag} · {current.team} · {current.env}</span></div>
        <div className="color-tile dark"><span>2 · LicenseGate proxy</span><strong>{decisionBadge(current.outcome).label}</strong>
          <span>{current.method} {current.endpoint}</span></div>
        <div className="color-tile lavender"><span>3 · Requested API</span><strong>{current.vendor || 'Unresolved'}</strong>
          <span>Gate response · {current.status_code} · {current.latency_ms} ms</span></div>
      </div> : <p>No matching requests in the recent feed.</p>}
      <details><summary>TableTonight service and key assignments</summary>
        <p>Each role uses a separate virtual key. These application routes describe intended usage. The feed below shows actual requests.</p>
        <Table head={['Service','Virtual key setting','Requested API']} rows={[
          ['search','SEARCH','Geoapify'],['search','EVENTS','Tickets.dev'],['search','HOLIDAYS','Calendarific'],
          ['planner','PLANNER','OpenWeather, Frankfurter'],['planner','ROUTE','FreeRoute'],
          ['notify','NOTIFY','Resend'],['concierge','CONCIERGE','Groq']
        ].map(([service, role, vendor]) => <tr key={role}><td>{service}-service</td><td>TT_KEY_{role}</td><td>{vendor}</td></tr>)}/>
      </details>
    </section>
    <section className="card">
      {current ? <RouteMap rows={rows.filter(e => e.vendor === current.vendor)} current={current} pin={pin} openTraffic={openTraffic}/> : <p>Waiting for requests.</p>}
    </section>
    {events.length > 0 && <section className="card">
      <RouteMap network rows={events} current={held ?? events[0]} pin={e => setNetworkId(e.id)} openTraffic={openTraffic}/>
      {held && <button className="secondary sm" onClick={() => setNetworkId(null)}>Follow latest across all APIs</button>}
    </section>}
  </>
}

function Keys({role}) {
  const [keys, error, load] = useLoad('keys')
  const [msg, setMsg] = useState('')
  const [fresh, setFresh] = useState(null)
  const [form, setForm] = useState({team: '', service: '', env: 'prod', priority: 'standard'})
  const admin = role === 'admin'
  const run = (path, body) => api(path, 'POST', body).then(r => {
    if (r.key) setFresh(r); setMsg(''); load() }).catch(e => setMsg(e.message))
  return <section className="card">
    <div className="card-head">
      <div className="card-head-left">
        <span className="circ-badge dark" aria-hidden="true">#</span>
        <div>
          <h2>Virtual keys ({(keys ?? []).length})</h2>
          <p className="muted">Hashed at rest; raw keys are displayed once.</p>
        </div>
      </div>
      {admin && <div className="form-row">
        <input placeholder="team" value={form.team} onChange={e => setForm({...form, team: e.target.value})} style={{width: 112}}/>
        <input placeholder="service" value={form.service} onChange={e => setForm({...form, service: e.target.value})} style={{width: 132}}/>
        <select value={form.env} onChange={e => setForm({...form, env: e.target.value})}>{['dev','staging','prod'].map(x => <option key={x}>{x}</option>)}</select>
        <select value={form.priority} onChange={e => setForm({...form, priority: e.target.value})}>{['critical','standard','batch'].map(x => <option key={x}>{x}</option>)}</select>
        <button className="sm mint" disabled={!form.team || !form.service} onClick={() => run('keys', form)}>Issue key</button>
      </div>}
    </div>
    {(error || msg) && <div className="error-banner" role="alert">{error || msg}</div>}
    {fresh && <div className="fresh-key" role="status">
      <span>New key for <b>{fresh.service}</b> (shown once): <code>{fresh.key}</code></span>
      <button className="secondary sm" onClick={() => setFresh(null)}>I have stored it</button>
    </div>}
    <Table scrollClass="tall" head={['ID','Prefix','Service','Team','Env','Priority','Expires','State','']} empty="No keys."
      rows={(keys ?? []).map(k => <tr key={k.id}>
        <td>#{k.id}</td>
        <td className="mono">{k.prefix}</td><td><b>{k.service}</b></td><td>{k.team}</td>
        <td>{k.env}</td><td>{k.priority}</td><td>{k.expires_at ?? '—'}</td>
        <td><span className={'tag ' + (k.is_active ? 'ok' : 'crit')}>{k.is_active ? 'active' : 'revoked'}</span></td>
        <td>{admin && k.is_active && <div className="form-row">
          <button className="secondary sm" onClick={() => window.confirm('Rotate? The old key stops working now.') && run('keys/' + k.id + '/rotate')}>Rotate</button>
          <button className="danger sm" onClick={() => window.confirm('Revoke? The service stops on its next call.') && run('keys/' + k.id + '/revoke')}>Revoke</button>
        </div>}</td>
      </tr>)}/>
  </section>
}

/* ---- Findings ---- */
function Findings({role}) {
  const [list, error, load] = useLoad('findings', 15000)
  const [msg, setMsg] = useState('')
  const reviewer = RANK[role] >= RANK.reviewer
  const rows = list ?? []
  const high = rows.filter(f => f.result?.severity === 'high').length
  const open = rows.filter(f => f.status === 'open').length
  const triage = (id, status, reason) => {
    const body = {status, reason}
    if (status === 'suppressed') body.suppressed_until = new Date(Date.now() + 30 * 864e5).toISOString()
    api('findings/' + id, 'PATCH', body).then(() => { setMsg(''); load() }).catch(e => setMsg(e.message))
  }
  return <>
    <div className="tile-grid-3">
      <div className="color-tile dark"><div className="tile-top"><span>Total findings</span></div><div className="tile-val">{rows.length}</div><div className="tile-sub">scanner & runtime</div></div>
      <div className="color-tile mint"><div className="tile-top"><span>Open</span></div><div className="tile-val">{open}</div><div className="tile-sub">pending triage</div></div>
      <div className="color-tile lavender"><div className="tile-top"><span>High severity</span></div><div className="tile-val">{high}</div><div className="tile-sub">review first</div></div>
    </div>
    <section className="card">
      <div className="card-head"><h2>Compliance & scanner findings</h2></div>
      {(error || msg) && <div className="error-banner" role="alert">{error || msg}</div>}
      <Table scrollClass="tall" head={['ID','Severity','Rule','File','Line','Status','']} empty="No scanner findings."
        rows={rows.map(f => <tr key={f.id}>
          <td>{f.id}</td>
          <td><span className={'tag ' + (f.result?.severity === 'high' ? 'crit' : 'warn')}>{show(f.result?.severity)}</span></td>
          <td>{show(f.result?.rule)}</td>
          <td className="mono">{show(f.result?.site?.file)}</td>
          <td className="num-col">{show(f.result?.site?.line)}</td>
          <td>{f.status}</td>
          <td>{reviewer && <div className="form-row">
            <button className="secondary sm" onClick={() => triage(f.id, 'investigating', 'investigating')}>Investigate</button>
            <button className="secondary sm" onClick={() => triage(f.id, 'suppressed', 'accepted_risk')}>Suppress 30d</button>
            <button className="sm mint" onClick={() => triage(f.id, 'fixed', 'fixed')}>Fixed</button>
          </div>}</td>
        </tr>)}/>
    </section>
  </>
}

/* ---- Inventory / API-BOM ---- */
function Inventory() {
  const [bom, error] = useLoad('api-bom', 30000)
  const vendors = bom?.vendors ?? []
  const valid = vendors.filter(v => v.certificate?.status === 'valid').length
  const openFindings = vendors.reduce((a, v) => a + (v.open_findings ?? 0), 0)
  const download = () => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(bom, null, 2)], {type: 'application/json'}))
    const a = Object.assign(document.createElement('a'), {href: url, download: 'api-bom.json'})
    a.click(); URL.revokeObjectURL(url)
  }
  return <>
    <div className="tile-grid-4">
      <div className="color-tile dark"><div className="tile-top"><span>Registered vendors</span></div><div className="tile-val">{vendors.length}</div><div className="tile-sub">HTTPS verified</div></div>
      <div className="color-tile mint"><div className="tile-top"><span>Valid TLS certs</span></div><div className="tile-val">{valid}/{vendors.length}</div><div className="tile-sub">min TLS 1.2</div></div>
      <div className="color-tile lavender"><div className="tile-top"><span>Pinned hosts</span></div><div className="tile-val">{vendors.filter(v => v.pinned).length}</div><div className="tile-sub">leaf SHA-256</div></div>
      <div className="color-tile light"><div className="tile-top"><span>Open findings</span></div><div className="tile-val">{openFindings}</div><div className="tile-sub">runtime & audit</div></div>
    </div>
    <section className="card">
      <div className="card-head">
        <h2>API-BOM & certificate status</h2>
        {bom && <button className="sm mint" onClick={download}>Download JSON</button>}
      </div>
      {error && <div className="error-banner" role="alert">{error}</div>}
      <Table scrollClass="tall" head={['Vendor','Host','TLS','Pinned','Cert','Expires','Policy','Consumers','Findings']}
        empty="No vendors registered."
        rows={vendors.map(v => <tr key={v.vendor}>
          <td><b>{v.vendor}</b></td>
          <td className="mono">{v.host}</td>
          <td>{v.minimum_tls}</td>
          <td>{v.pinned ? 'yes' : 'no'}</td>
          <td><span className={'tag ' + (v.certificate?.status === 'valid' ? 'ok' : 'warn')}>{v.certificate?.status ?? 'unknown'}</span></td>
          <td className="mono">{(v.certificate?.not_after ?? '—').slice(0, 10)}</td>
          <td>{v.policy ? `v${v.policy.version} · ${v.policy.mode} · ${v.policy.on_limit}` : 'none'}</td>
          <td style={{whiteSpace: 'normal', maxWidth: 260}}>{v.consumers.map(c => `${c.service} (${c.logged_requests})`).join(', ') || '—'}</td>
          <td className="num-col">{v.open_findings}</td>
        </tr>)}/>
    </section>
  </>
}

/* ---- 100% Limit Alert Modal ---- */
function LimitAlertModal({item, onClose, onApplied}) {
  const [mode, setMode] = useState(item.on_limit_mode === 'block' || item.on_limit_mode === 'require_approval' ? 'allow_overage' : item.on_limit_mode)
  const [capPct, setCapPct] = useState('20')
  const [reason, setReason] = useState('Approved from 100% console alert')
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  const apply = async e => {
    e.preventDefault()
    setBusy(true); setMsg('')
    try {
      const body = {mode, reason: reason.trim()}
      if (mode === 'allow_overage' && capPct) body.overage_cap_pct = Number(capPct)
      await api('licenses/' + item.license_id + '/limit-behavior', 'POST', body)
      onApplied()
    } catch (err) { setMsg(err.message) }
    finally { setBusy(false) }
  }
  return <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="lg-limit-alert-title">
    <form className="modal" onSubmit={apply}>
      <h2 id="lg-limit-alert-title">Quota limit reached (100%) — {item.vendor}</h2>
      <p className="muted"><b>{item.used} / {item.quota} ({item.pct}%)</b> in current {item.window} window · active rule: <b>{item.on_limit_mode}</b> ({item.mode}).</p>
      <div className="modal-metrics">
        <div className="modal-m mint">Saved (80% cache): <b>{item.cache_hits} · {money(item.saved_by_cache_usd)}</b></div>
        <div className="modal-m lavender">Saved (95% shed): <b>{item.shed_count} · {money(item.saved_by_shed_usd)}</b></div>
        <div className="modal-m">Blocked / deferred: <b>{item.blocked_count + item.deferred_count} · {money(item.saved_by_limit_usd)}</b></div>
        <div className="modal-m">Total saved: <b>{money(item.total_saved_usd)}</b> (overage {money(item.overage_cost_usd)})</div>
      </div>
      <div className="modal-row">
        <label>Action
          <select value={mode} onChange={e => setMode(e.target.value)}>
            {ON_LIMIT_MODES.map(([v, label]) => <option key={v} value={v}>{label}</option>)}</select>
        </label>
        {mode === 'allow_overage' && <label style={{maxWidth: 100}}>Cap %
          <input type="number" min="1" step="1" value={capPct} onChange={e => setCapPct(e.target.value)}/>
        </label>}
      </div>
      <div className="modal-row">
        <label>Reason (audit-logged)
          <input required value={reason} onChange={e => setReason(e.target.value)}/>
        </label>
      </div>
      {msg && <p role="alert">{msg}</p>}
      <div className="modal-row" style={{justifyContent: 'flex-end'}}>
        <button type="button" className="secondary" onClick={onClose}>Dismiss</button>
        <button type="submit" className="mint" disabled={busy || !reason.trim()}>{busy ? 'Applying…' : 'Apply decision now'}</button>
      </div>
    </form>
  </div>
}

const TABS = [
  ['overview', 'Overview', 1],
  ['proxy', 'Proxy flow', 2],
  ['traffic', 'Traffic', 1],
  ['policies', 'Policies', 1],
  ['keys', 'Keys', 2],
  ['findings', 'Findings', 1],
  ['inventory', 'Vendors & certificates', 2],
]

function Console() {
  const [session, setSession] = useState(null)
  const [limits, setLimits] = useState([])
  const [dismissed, setDismissed] = useState({})
  const [audit, setAudit] = useState(null)
  const [tab, setTab] = useState('overview')
  const [trafficVendor, setTrafficVendor] = useState('all')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [events, feedFailed] = useLiveFeed(200, session?.role)
  const openTraffic = v => { setTrafficVendor(v || 'all'); setTab('traffic') }

  const refresh = () => api('overview').then(setSession).catch(e => { if (e instanceof AuthError) setSession(null); else setError(e.message) })
    .finally(() => setBusy(false))
  const refreshLimits = () => api('limits-overview').then(setLimits).catch(() => {})
  useEffect(() => { refresh() }, [])
  useEffect(() => {
    if (!session) return
    refreshLimits()
    const t = setInterval(refresh, 30000)
    const lt = setInterval(refreshLimits, 2000)
    return () => { clearInterval(t); clearInterval(lt) }
  }, [session?.role])

  async function login(token, name) {
    setBusy(true); setError('')
    try { await api('login', 'POST', {token, name}); await refresh() }
    catch (e) { setError(e instanceof AuthError ? 'That token was not accepted. Use LG_ADMIN_TOKEN from .env (or the viewer or reviewer token if you were given one).' : e.message); setBusy(false) }
  }
  const logout = () => api('logout', 'POST').catch(() => {}).finally(() => {setSession(null); setTab('overview')})
  const role = session?.role, rank = RANK[role] ?? 0
  const alertItem = role === 'admin'
    ? limits.find(x => x.needs_attention && !dismissed[x.vendor + ':' + x.on_limit_mode + ':' + x.license_id])
    : null
  const tabTitle = TABS.find(t => t[0] === tab)?.[1] ?? 'Overview'

  if (!session) {
    return <div className="login-shell">
      <form className="login-card" onSubmit={e => {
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
        <div className="login-brand"><span className="brand-dot">L</span> LicenseGate Control Plane</div>
        <h1>Sign in</h1>
        <p className="login-sub">Use your role token from the local environment.</p>
        {error && <div className="login-err" role="alert">{error}</div>}
        <label>Console token<input required type="password" name="token" autoComplete="off"/></label>
        <label>Your name (optional, recorded in audit log)<input name="name" maxLength="32" placeholder="e.g. alex-smith" autoComplete="off"/></label>
        <button disabled={busy}>Continue →</button>
      </form>
    </div>
  }

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand"><span className="brand-dot">L</span> LicenseGate</div>
      <nav aria-label="Primary">
        {TABS.filter(t => rank >= t[2]).map(([id, label]) =>
          <button key={id} aria-current={tab === id ? 'page' : undefined} className={tab === id ? 'on' : ''} onClick={() => setTab(id)}>{label}</button>)}
      </nav>
      <div className="sidebar-foot">
        <div className="role-row"><span>Role</span><b>{role}</b></div>
        <button disabled={busy} onClick={logout}>Sign out</button>
      </div>
    </aside>
    <div className="workspace">
      <header className="topbar">
        <div className="topbar-title">
          <h1>{tabTitle}</h1>
          <span className="topbar-sub">{limits.length} policies · {limits.filter(x => x.mode === 'enforce').length} enforced</span>
        </div>
        <div className="topbar-actions">
          {audit && <span className={'audit-inline' + (Object.values(audit).every(r => r.ok) ? '' : ' bad')}>
            {Object.entries(audit).map(([n, r]) => <span key={n}>{n.replaceAll('_', ' ')}: {r.rows} {r.ok ? 'Verified' : 'Failed'}</span>)}
          </span>}
          {role === 'admin' && <button className="secondary sm" onClick={() => api('audit').then(setAudit).catch(e => setError(e.message))}>Verify audit chains</button>}
        </div>
      </header>
      <main className="content">
        {error && <div className="error-banner" role="alert">{error}</div>}
        {tab === 'overview' && <Overview forecasts={session.forecasts} limits={limits} events={events} onOpenTraffic={openTraffic}/>}
        {tab === 'proxy' && rank >= 2 && <ProxyDemo events={events} failed={feedFailed} openKeys={() => setTab('keys')} openTraffic={openTraffic}/>}
        {tab === 'traffic' && <Feed events={events} failed={feedFailed} initialVendor={trafficVendor}/>}
        {tab === 'policies' && <Policies role={role}/>}
        {tab === 'keys' && <Keys role={role}/>}
        {tab === 'findings' && <Findings role={role}/>}
        {tab === 'inventory' && <Inventory/>}
      </main>
    </div>
    {alertItem && <LimitAlertModal item={alertItem}
      onClose={() => setDismissed(d => ({...d, [alertItem.vendor + ':' + alertItem.on_limit_mode + ':' + alertItem.license_id]: true}))}
      onApplied={() => { refreshLimits(); refresh() }}/>}
  </div>
}

createRoot(document.getElementById('root')).render(<Console/>)
