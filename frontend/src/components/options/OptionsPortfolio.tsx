import { storePreference } from '../../lib/browserPreferences.ts'
import { useCallback, useEffect, useRef, useState } from 'react'
import { ErrorState, LoadingState } from '../LoadingState'
import { StatsStrip, type StatItem } from '../StatsStrip'
import {
  fmtMoney, fmtNumber, fmtQuantity, isoDay, parseQuantity, qualitySummary, shortTime, SOURCE_LABELS, sourceBadge, tone
} from '../../lib/optionsPortfolio'
import type {
  PortfolioExpiry, PortfolioFuture, PortfolioPosition, PortfolioResponse, PortfolioSource, PortfolioStrike, PortfolioTotals
} from '../../types/optionsPortfolio'
import { Help, Panel } from './OptionsShared'
import { useApi } from '../../hooks/useApi'
import { fetchJson } from '../../lib/http.ts'

const API = '/api/options/portfolio'
const SOURCE_KEY = 'options-portfolio-source'
const input = 'rounded border border-edge bg-ink px-2 py-1 text-xs text-foreground focus:border-accent focus:outline-none'
const button = 'rounded border border-edge px-2.5 py-1 text-xs text-foreground hover:bg-hover disabled:opacity-40'
const primary = 'rounded border border-accent/60 bg-accent/10 px-2.5 py-1 text-xs font-medium text-accent-text hover:bg-accent/20 disabled:opacity-40'

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  // Calls with options (the mutations) send JSON; plain reads keep fetch's defaults.
  return fetchJson(url, { ...init, ...(init && { headers: { 'Content-Type': 'application/json' } }), failure: status => `Portfolio request failed: ${status}` })
}

function storedSource(): PortfolioSource {
  try {
    return localStorage.getItem(SOURCE_KEY) === 'live' ? 'live' : 'latest'
  } catch {
    return 'latest'
  }
}

// Add forms ----------------------------------------------------------------------------------------------
function useList<T>(url: string | null, pick: (body: Record<string, unknown>) => T[]) {
  const { data, error, loading } = useApi(signal =>
    url ? call<Record<string, unknown>>(url, { signal }) : Promise.resolve(null), [url])
  return { items: data ? pick(data) : [], error, loading: url != null && loading }
}

function CommonFields({ quantity, setQuantity, broker, setBroker, note, setNote }: {
  quantity: string; setQuantity: (v: string) => void; broker: string; setBroker: (v: string) => void; note: string; setNote: (v: string) => void
}) {
  const invalid = quantity !== '' && parseQuantity(quantity) == null
  return <>
    <label className="flex flex-col gap-1 text-[11px] text-muted">Quantity (± signed)
      <input
        className={`${input} w-24 font-mono ${invalid ? 'border-negative' : ''}`}
        value={quantity}
        placeholder="-3"
        onChange={e => setQuantity(e.target.value)}
      />
    </label>
    <label className="flex flex-col gap-1 text-[11px] text-muted">Broker
      <input className={`${input} w-28`} value={broker} maxLength={60} placeholder="optional" onChange={e => setBroker(e.target.value)} />
    </label>
    <label className="flex flex-col gap-1 text-[11px] text-muted">Note
      <input className={`${input} w-40`} value={note} maxLength={300} placeholder="optional" onChange={e => setNote(e.target.value)} />
    </label>
  </>
}

function AddForm({ kind, onSubmit, onClose }: { kind: 'FUTURE' | 'OPTION'; onSubmit: (body: Record<string, unknown>) => Promise<void>; onClose: () => void }) {
  const [product, setProduct] = useState<'CL' | 'MCL'>('CL')
  const [future, setFuture] = useState('')
  const [expiry, setExpiry] = useState('')
  const [right, setRight] = useState<'C' | 'P'>('P')
  const [contract, setContract] = useState('')
  const [quantity, setQuantity] = useState('')
  const [broker, setBroker] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const futures = useList<PortfolioFuture>(`${API}/futures?product=${product}`, b => b.futures as PortfolioFuture[])
  const expiries = useList<PortfolioExpiry>(kind === 'OPTION' && future ? `${API}/expiries?future=${future}` : null, b => b.expiries as PortfolioExpiry[])
  const strikes = useList<PortfolioStrike>(
    kind === 'OPTION' && expiry ? `${API}/strikes?expiry_id=${expiry}&right=${right}` : null,
    b => b.contracts as PortfolioStrike[]
  )
  const qty = parseQuantity(quantity)
  const target = kind === 'FUTURE' ? future : contract
  const submit = async () => {
    if (!target || qty == null) return
    setBusy(true)
    setError(null)
    try {
      await onSubmit({ instrument_type: kind, [kind === 'FUTURE' ? 'future_con_id' : 'option_con_id']: target, quantity: qty, broker, note })
      onClose()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  const select = `${input} min-w-28`
  return <section className="rounded-xl border border-accent/30 bg-panel p-4">
    <div className="flex flex-wrap items-end gap-3">
      <h3 className="mr-2 self-center text-sm font-semibold text-white">{kind === 'FUTURE' ? 'Add future' : 'Add option'}</h3>
      <label className="flex flex-col gap-1 text-[11px] text-muted">Product
        <select
          className={select}
          value={product}
          onChange={e => {
            setProduct(e.target.value as 'CL' | 'MCL')
            setFuture('')
            setExpiry('')
            setContract('')
          }}
        >
          <option value="CL">CL (1,000 bbl)</option><option value="MCL">MCL (100 bbl)</option>
        </select>
      </label>
      <label className="flex flex-col gap-1 text-[11px] text-muted">{kind === 'FUTURE' ? 'Contract' : 'Underlying future'}
        <select className={select} value={future} onChange={e => {
          setFuture(e.target.value)
          setExpiry('')
          setContract('')
        }}>
          <option value="">{futures.loading ? 'Loading…' : futures.items.length ? 'Select…' : 'None stored'}</option>
          {futures.items.map(f => <option
            key={f.con_id}
            value={f.con_id}
          >{f.code} · exp {isoDay(f.expiry)}{kind === 'OPTION' ? ` · ${f.option_expiries} opt exp` : ''}</option>)}
        </select>
      </label>
      {kind === 'OPTION' ? <>
        <label className="flex flex-col gap-1 text-[11px] text-muted">Option expiry
          <select className={select} value={expiry} disabled={!future} onChange={e => {
            setExpiry(e.target.value)
            setContract('')
          }}>
            <option value="">{expiries.loading ? 'Loading…' : future && !expiries.items.length ? 'None stored' : 'Select…'}</option>
            {expiries.items.map(e => <option key={e.id} value={e.id}>{isoDay(e.expiry)} · {e.trading_class}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-muted">Right
          <select className={select} value={right} onChange={e => {
            setRight(e.target.value as 'C' | 'P')
            setContract('')
          }}>
            <option value="C">CALL</option><option value="P">PUT</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-muted">Strike
          <select className={select} value={contract} disabled={!expiry} onChange={e => setContract(e.target.value)}>
            <option value="">{strikes.loading ? 'Loading…' : 'Select…'}</option>
            {strikes.items.map(s => <option key={s.con_id} value={s.con_id}>{s.strike}{right}{s.delta != null ? ` · Δ ${s.delta.toFixed(2)}` : ''}</option>)}
          </select>
        </label>
      </> : null}
      <CommonFields {...{ quantity, setQuantity, broker, setBroker, note, setNote }} />
      <button className={primary} disabled={busy || !target || qty == null} onClick={submit}>{busy ? 'Adding…' : 'Add'}</button>
      <button className={button} onClick={onClose}>Cancel</button>
    </div>
    {futures.error || expiries.error || strikes.error || error ? <p className="mt-2 text-xs text-negative">
      {futures.error || expiries.error || strikes.error || error}
    </p> : null}
    {!futures.loading && !futures.items.length ? <p className="mt-2 text-xs text-amber">No {product} futures stored yet. Discover the contracts once with <code className="font-mono">python sync_options.py --job catalog --symbol {product}</code> (live TWS / IB Gateway, no market data).</p> : null}
    {kind === 'OPTION' && contract ? <p className="mt-2 text-[11px] text-muted">IBKR conId {contract}</p> : null}
  </section>
}

// Positions table --------------------------------------------------------------------------------------------
const TONES = {
  live: 'border-positive/50 text-positive',
  snapshot: 'border-edge text-subtle',
  fallback: 'border-amber/60 text-amber',
  none: 'border-negative/50 text-negative',
  muted: 'border-edge text-muted'
}

function PositionRow({ row, onPatch, onDelete }: {
  row: PortfolioPosition;
  onPatch: (id: number, body: Record<string, unknown>) => Promise<void>;
  onDelete: (id: number) => Promise<void>
}) {
  const [editing, setEditing] = useState(false)
  const [quantity, setQuantity] = useState(String(row.quantity))
  const [broker, setBroker] = useState(row.broker ?? '')
  const [note, setNote] = useState(row.note ?? '')
  const [error, setError] = useState<string | null>(null)
  const v = row.values
  const e = row.exposure
  const badge = sourceBadge(row)
  const option = row.instrument_type === 'OPTION'
  const save = async () => {
    const qty = parseQuantity(quantity)
    if (qty == null) {
      setError('Quantity must be a non-zero integer')
      return
    }
    try {
      await onPatch(
        row.id,
        {
          quantity: qty,
          broker,
          note
        }
      )
      setEditing(false)
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }
  const cell = 'py-1.5 px-2 text-right font-mono'
  const title = [
    row.local_symbol,
    row.option_con_id ? `option conId ${row.option_con_id}` : null,
    `future conId ${row.future_con_id}`,
    `multiplier ${row.multiplier ?? '—'} bbl`,
    row.note,
    ...row.warnings,
    row.data.fallback_reason ? `fallback: ${row.data.fallback_reason}` : null
  ].filter(Boolean).join('\n')
  return <tr className={`border-t border-edge/70 ${row.expired ? 'opacity-50' : ''}`}>
    <td className="py-1.5 pr-2" title={title}>
      <div className="font-mono text-foreground">{row.label}</div>
      <div className="text-[10px] text-muted">
        {row.detail}
        {row.broker ? ` · ${row.broker}` : ''}
        {row.same_contract ? <span className="text-accent-text"> · {row.same_contract.rows} rows, net {fmtQuantity(row.same_contract.net_quantity)}</span> : null}
        {row.expires_today && !row.expired ? <span className="text-amber"> · expires today</span> : null}
        {row.warnings.length ? <span className="text-amber"> · ⚠</span> : null}
      </div>
    </td>
    <td className={cell}>
      {editing ? <input
        className={`${input} w-16 text-right`}
        value={quantity}
        onChange={ev => setQuantity(ev.target.value)}
        onKeyDown={ev => ev.key === 'Enter' && save()}
      /> : <span className={row.quantity < 0 ? 'text-negative' : 'text-positive'}>
        {fmtQuantity(row.quantity)}
      </span>}
    </td>
    <td
      className={cell}
      title={option ? `bid ${fmtNumber(
        v.bid,
        2,
        false
      )} · ask ${fmtNumber(
        v.ask,
        2,
        false
      )} · last ${fmtNumber(
        v.last,
        2,
        false
      )}${v.price_source ? `\nprice = ${v.price_source}` : ''}` : undefined}
    >
      {fmtNumber(v.price, 2, false)}
      {option ? <div className="text-[10px] text-muted">
        {v.iv != null ? `IV ${(v.iv * 100).toFixed(1)}%` : ''}
        {v.underlying_price != null ? ` · F ${fmtNumber(
          v.underlying_price,
          2,
          false
        )}` : ''}
      </div> : null}
    </td>
    <td className={cell}>{option ? fmtNumber(v.delta, 3) : '1'}</td>
    <td className={cell}>{option ? fmtNumber(v.gamma, 4, false) : '0'}</td>
    <td className={cell}>{option ? fmtNumber(v.theta, 4) : '0'}</td>
    <td className={`${cell} text-foreground`}>{fmtNumber(e.cl_delta, 3)}<div className="text-[10px] text-muted">{fmtNumber(e.barrel_delta, 0)} bbl</div></td>
    <td className={cell}>{fmtNumber(e.cl_gamma, 3)}</td>
    <td className={cell}>{fmtMoney(e.theta_usd)}</td>
    <td className={cell}>{fmtMoney(e.vega_usd)}</td>
    <td className="px-2 py-1.5">
      <span
        title={row.data.fallback_reason ? `Live unavailable: ${row.data.fallback_reason}` : undefined}
        className={`whitespace-nowrap rounded border px-1.5 py-0.5 text-[10px] ${TONES[badge.tone]}`}
      >
        {badge.text}
      </span>
      {row.status === 'partial' && row.missing.length ? <div className="mt-0.5 text-[10px] text-amber">no {row.missing.join(', ')}</div> : null}
    </td>
    <td className="py-1.5 pl-2 text-right">
      {editing ? <div className="flex flex-col items-end gap-1">
        <input className={`${input} w-24`} value={broker} maxLength={60} placeholder="broker" onChange={ev => setBroker(ev.target.value)} />
        <input className={`${input} w-24`} value={note} maxLength={300} placeholder="note" onChange={ev => setNote(ev.target.value)} />
        <div className="flex gap-1">
          <button
            className={primary}
            onClick={save}
          >Save</button>
          <button
            className={button}
            onClick={() => {
              setEditing(false)
              setQuantity(String(row.quantity))
              setError(null)
            }}
          >×</button>
        </div>
        {error ? <span className="text-[10px] text-negative">{error}</span> : null}
      </div> : <div className="flex justify-end gap-1">
        <button className={button} onClick={() => setEditing(true)}>Edit</button>
        <button
          className={button}
          onClick={() => { if (window.confirm(`Delete ${fmtQuantity(row.quantity)} ${row.label}?`)) onDelete(row.id).catch(err => setError(String(err))) }}
        >Delete</button>
      </div>}
    </td>
  </tr>
}

// Breakdown -------------------------------------------------------------------------------------------------
function missingNote(t: PortfolioTotals) {
  const gaps = [t.missing.cl_delta ? `${t.missing.cl_delta} without delta` : null, t.missing.cl_gamma ? `${t.missing.cl_gamma} without gamma` : null,
    t.missing.theta_usd ? `${t.missing.theta_usd} without theta` : null].filter(Boolean)
  return gaps.length ? gaps.join(', ') : null
}

function BreakdownTable({ title, rows }: { title: string; rows: Array<{ key: string; label: React.ReactNode; totals: PortfolioTotals; strong?: boolean }> }) {
  return <div className="min-w-0 flex-1 overflow-x-auto">
    <h3 className="mb-1 text-xs font-semibold text-subtle">{title}</h3>
    <table className="w-full text-xs">
      <thead className="text-muted"><tr>
        <th className="py-1 pr-2 text-left font-medium"></th>
        <th className="px-2 text-right font-medium">Δ (CL)</th>
        <th className="px-2 text-right font-medium">Δ bbl</th>
        <th className="px-2 text-right font-medium">Γ (CL/$1)</th>
        <th className="px-2 text-right font-medium">Θ/day</th>
        <th className="pl-2 text-right font-medium">#</th>
      </tr></thead>
      <tbody>
        {rows.map(({ key, label, totals: t, strong }) => <tr
          key={key}
          className={`border-t border-edge/70 ${strong ? 'font-semibold text-white' : ''}`}
          title={missingNote(t) ?? undefined}
        >
        <td className="py-1 pr-2">{label}{missingNote(t) ? <span className="text-amber"> *</span> : null}</td>
        <td className="px-2 text-right font-mono">{fmtNumber(t.cl_delta, 2)}</td>
        <td className="px-2 text-right font-mono">{fmtNumber(t.barrel_delta, 0)}</td>
        <td className="px-2 text-right font-mono">{fmtNumber(t.cl_gamma, 3)}</td>
        <td className="px-2 text-right font-mono">{fmtMoney(t.theta_usd)}</td>
        <td className="pl-2 text-right font-mono text-muted">{t.positions}</td>
      </tr>)}
      </tbody>
    </table>
  </div>
}

// Page -----------------------------------------------------------------------------------------------------
/** Options Flow -> Portfolio: manual cross-broker CL/MCL positions and their net Greeks. */
export function OptionsPortfolio() {
  const [source, setSourceState] = useState<PortfolioSource>(storedSource)
  const [result, setData] = useState<PortfolioResponse | null>(null)
  const data = result?.source === source ? result : null
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>('Loading portfolio…')
  const [adding, setAdding] = useState<'FUTURE' | 'OPTION' | null>(null)
  const [liveNote, setLiveNote] = useState<PortfolioResponse['live_refresh'] | null>(null)

  // Only the newest request may update the page: a slow live refresh must not land after a switch to Latest Sync.
  const latestRequest = useRef(0)
  const pending = useRef<AbortController | null>(null)
  const load = useCallback(async (mode: PortfolioSource, refreshLive: boolean) => {
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    const request = ++latestRequest.current
    setError(null)
    setBusy(refreshLive ? 'Requesting live IBKR data for held contracts…' : 'Loading…')
    try {
      const body = refreshLive ? await call<PortfolioResponse>(
        `${API}/live`,
        {
          method: 'POST',
          body: '{}',
          signal: controller.signal
        }
      ) : await call<PortfolioResponse>(`${API}?source=${mode}`, { signal: controller.signal })
      if (controller.signal.aborted || request !== latestRequest.current) return
      setData(body)
      setError(null)
      if (refreshLive) setLiveNote(body.live_refresh ?? null)
    } catch (e) {
      if (!controller.signal.aborted && request === latestRequest.current) {
        setData(null)
        setLiveNote(null)
        setError(e instanceof Error ? e.message : String(e))
      }
    } finally {
      // A position edit supersedes the result, not the request: only a newer load keeps the page busy.
      if (pending.current === controller) {
        pending.current = null
        if (!controller.signal.aborted) setBusy(null)
      }
    }
  }, [])

  // Live mode requests IBKR on entry (and Refresh); Latest Sync only reads stored observations.
  useEffect(() => {
    void load(source, source === 'live')
    return () => {
      pending.current?.abort()
    }
  }, [source, load])

  const setSource = (mode: PortfolioSource) => {
    if (mode === source) return
    latestRequest.current++
    pending.current?.abort()
    setData(null)
    setError(null)
    setBusy('Loading…')
    try {
      storePreference(SOURCE_KEY, mode)
    } catch { /* private mode */ }
    if (mode === 'latest') setLiveNote(null)
    setSourceState(mode)
  }
  const mutate = async (url: string, method: string, body?: Record<string, unknown>) => {
    const request = ++latestRequest.current
    const result = await call<PortfolioResponse>(`${url}?source=${source}`, { method, body: JSON.stringify(body ?? {}) })
    if (request !== latestRequest.current) return
    setData(result)
    // A newly added contract has no live values yet: fetch them (quantity edits reuse the cached ones).
    if (source === 'live' && method === 'POST') void load('live', true)
  }

  const t = data?.totals
  const q = data?.quality
  // A headline never hides a gap: positions without the value are named next to it.
  const gap = (key: keyof PortfolioTotals['missing'], text: string) => t && t.missing[key] ? `excl. ${t.missing[key]} without confirmed exposure` : text
  const cards: StatItem[] = t && q ? [
    { label: 'Net delta', value: `${fmtNumber(t.cl_delta, 2)} CL`, tone: tone(t.cl_delta), detail: gap('cl_delta', 'CL-equivalent futures (MCL = 0.1)') },
    {
      label: 'Barrel delta',
      value: `${fmtNumber(
        t.barrel_delta,
        0
      )} bbl`,
      tone: tone(t.barrel_delta),
      detail: gap(
        'barrel_delta',
        'P&L ≈ this × $ move per bbl'
      )
    },
    {
      label: 'Gamma',
      value: `${fmtNumber(
        t.cl_gamma,
        3
      )} CL / $1`,
      tone: tone(t.cl_gamma),
      detail: gap(
        'cl_gamma',
        `${fmtNumber(
          t.barrel_gamma,
          0
        )} bbl-delta / $1`
      )
    },
    { label: 'Theta / day', value: fmtMoney(t.theta_usd), tone: tone(t.theta_usd), detail: gap('theta_usd', 'USD per calendar day') },
    { label: 'Vega', value: fmtMoney(t.vega_usd), tone: 'neutral', detail: gap('vega_usd', 'USD per +1 vol point') },
    {
      label: 'Greeks',
      value: q.options ? `${q.source === 'live' ? q.live : q.snapshot}/${q.options}` : '—',
      tone: q.no_data || q.fallback ? 'negative' : 'neutral',
      detail: qualitySummary(q)
    }
  ] : []
  const sourceLine = !data ? null : data.source === 'live'
    ? q && q.options && !q.live ? <span className="text-amber">Data source: Live IBKR selected, but no option has live Greeks: showing labelled snapshots</span>
    : <>Data source: <span className="text-positive">Live IBKR</span>{q?.live_at ? ` · ${shortTime(q.live_at)}` : ''}{q?.fallback ? <span className="text-amber"> · {q.fallback} position{q.fallback === 1 ? '' : 's'} on snapshot fallback</span> : null}</>
    : <>Data source: Latest Sync{q?.newest ? ` · ${shortTime(q.newest)}` : ''}{q?.mixed_snapshot_times ? <span className="text-amber"> · mixed snapshot times ({q.snapshot_times.length}, oldest {shortTime(q.oldest)})</span> : null}</>

  return <div className="space-y-4">
    <div className="flex flex-wrap items-center gap-2">
      <div className="flex items-center gap-1 rounded-lg border border-edge bg-panel p-1 text-xs" role="radiogroup" aria-label="Greeks source">
        <span className="px-1.5 text-muted">Greeks source</span>
        {(['latest', 'live'] as const).map(mode => <button key={mode} role="radio" aria-checked={source === mode} onClick={() => setSource(mode)}
          className={`rounded px-2.5 py-1 ${source === mode ? 'bg-accent/15 text-accent-text' : 'text-subtle hover:bg-hover'}`}>{SOURCE_LABELS[mode]}</button>)}
      </div>
      <button className={button} disabled={busy != null} onClick={() => load(source, source === 'live')}>↻ Refresh</button>
      <span className="flex-1" />
      <button className={primary} onClick={() => setAdding('FUTURE')}>+ Future</button>
      <button className={primary} onClick={() => setAdding('OPTION')}>+ Option</button>
    </div>

    {adding ? <AddForm key={adding} kind={adding} onClose={() => setAdding(null)} onSubmit={body => mutate(`${API}/positions`, 'POST', body)} /> : null}
    {error ? <ErrorState message={error} /> : null}
    {!data && busy ? <LoadingState label={busy} /> : null}

    {data ? <>
      <StatsStrip items={cards} />
      <p className="text-xs text-muted">
        {sourceLine}
        {busy ? <span className="ml-2">
          <span className="mr-1 inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />
          {busy}
        </span> : null}
      </p>
      {source === 'live' && liveNote && liveNote.status !== 'ok' && liveNote.status !== 'empty' ? <p
        role="alert"
        className="rounded border border-amber/40 bg-amber/5 px-3 py-2 text-xs text-amber"
      >
        {liveNote.status === 'failed' ? `Live IBKR unavailable (${liveNote.error ?? 'unknown error'}). Every option shows its latest stored snapshot, labelled SNAPSHOT.`
          : `Live IBKR: Greeks for ${liveNote.received_greeks}/${liveNote.options} options${liveNote.errors.length ? ` · ${liveNote.errors.slice(
            0,
            3
          ).map(e => `${e.con_id}: ${e.message}`).join('; ')}` : ''}. Missing ones fall back to their snapshot.`}
      </p> : null}

      <Panel
        title="Positions"
        subtitle="Manual cross-broker positions. Quantity sign = long/short; IBKR Greeks are per long option, so the sign comes only from quantity."
        actions={<Help text={`Δ, Γ, Θ: IBKR per ONE long option on its own future (CL or MCL), per +1 USD/bbl; Θ = USD/bbl per calendar day.\nΔ CL = qty × Δ × multiplier / 1000. Γ CL/$1 = qty × Γ × multiplier / 1000.\nΘ/day = qty × Θ × multiplier (USD). Vega = qty × vega × multiplier (USD per vol point).\nMultiplier = IBKR contract multiplier (CL 1000, MCL 100 bbl), applied once.`} />}
      >
        {data.positions.length ? <div className="overflow-x-auto">
          <table className="w-full min-w-[980px] text-xs">
            <thead className="text-muted"><tr>
              <th className="py-1 pr-2 text-left font-medium">Instrument</th>
              <th className="px-2 text-right font-medium">Qty</th>
              <th className="px-2 text-right font-medium">Price</th>
              <th
                className="px-2 text-right font-medium"
                title="IBKR option delta (per long option)"
              >Δ</th>
              <th
                className="px-2 text-right font-medium"
                title="IBKR gamma per +1 USD/bbl"
              >Γ</th>
              <th className="px-2 text-right font-medium" title="IBKR theta, USD/bbl per calendar day">Θ</th>
              <th className="px-2 text-right font-medium" title="CL-equivalent delta contribution (and barrels)">Δ CL</th>
              <th className="px-2 text-right font-medium" title="CL-equivalent delta change per +1 USD/bbl">Γ CL/$1</th>
              <th className="px-2 text-right font-medium">Θ/day</th>
              <th className="px-2 text-right font-medium">Vega</th>
              <th className="px-2 text-left font-medium">Source</th>
              <th className="pl-2 text-right font-medium">Actions</th>
            </tr></thead>
            <tbody>{data.positions.map(row => <PositionRow key={`${row.id}:${row.updated_at}`} row={row}
              onPatch={(id, body) => mutate(`${API}/positions/${id}`, 'PATCH', body)} onDelete={id => mutate(`${API}/positions/${id}`, 'DELETE')} />)}</tbody>
          </table>
        </div> : <p className="py-6 text-center text-sm text-muted">No positions yet. Add futures and options with <b>+ Future</b> / <b>+ Option</b>.</p>}
      </Panel>

      {data.positions.length ? <Panel
        title="Breakdown"
        subtitle="Expired positions are excluded. Totals sum the positions that have the value; * marks a gap (hover). Gamma summed across futures months assumes they move together."
      >
        <div className="flex flex-col gap-5 lg:flex-row">
          <BreakdownTable
            title="By instrument"
            rows={data.breakdown.by_kind.map(k => ({
              key: k.key,
              label: k.key === 'total' ? 'TOTAL' : k.key[0].toUpperCase() + k.key.slice(1),
              totals: k,
              strong: k.key === 'total'
            }))}
          />
          <BreakdownTable
            title="By futures contract"
            rows={[
              ...data.breakdown.by_future.map(f => ({
                key: String(f.future_con_id),
                label: <span className="font-mono">
                  {f.future_code}
                  {f.expired ? <span className="text-muted"> (expired)</span> : null}
                </span>,
                totals: f
              })),
            { key: 'total', label: 'TOTAL', totals: data.totals, strong: true }
            ]}
          />
        </div>
      </Panel> : null}
    </> : null}
  </div>
}
