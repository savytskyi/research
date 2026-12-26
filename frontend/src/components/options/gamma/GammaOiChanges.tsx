import { useEffect, useState } from 'react'
import { SegmentedControl } from '../../Controls'
import { ErrorState, LoadingState } from '../../LoadingState'
import { CALL_COLOR, fmtCount, fmtGreek, fmtStrike, inStrikeWindow, PUT_COLOR, utcMinute } from '../../../lib/optionsFlow'
import {
  fmtOiGex, fmtOiPct, GAMMA_COMPARE_LABELS, gammaChangeBars, gammaExpiryKey, OI_EXPIRY_STATE_LABELS, OI_GAMMA_STATUS_LABELS, OI_GAMMA_UNITS, OI_SIDES,
  OI_SORTS, oiCompareParam, oiStrikeBars, optionExpiryLabel, parseGammaExpiry, type OiSide
} from '../../../lib/optionsGamma'
import type { GammaOiChangesResponse, OiChangeRow, OiChangeStrike, OiChangeTotals, OiCoverageDay, OiGammaUnit } from '../../../../shared/types/optionsGamma'
import { Panel, StrikeChart, UpdatingTag, type StrikeChartRow, type StrikeSeries } from '../OptionsShared'
import { useGamma } from './GammaContext'
import { NoGamma, PanelNote, QualityWarnings, SignedLabel, TipRow, tooltipBox, useGammaQuery } from './GammaShared'
import { share } from '../../../lib/numbers'

// Darker steps of the call / put hues mark a net reduction; calls plot above zero, puts below, for separation only.
const CALL_DOWN_COLOR = '#1f8fb8'
const PUT_DOWN_COLOR = '#b8427f'
const NET_COLOR = '#e2e8f0'
const count = (value: number | null | undefined) => fmtCount(value)
const signed = (value: number | null | undefined) => fmtCount(value, true)
/** pricing/cme_calendar.py holiday key (`good_friday`) as words. */
const holidayName = (key: string | null) => (key ?? 'holiday').replace(/_/g, ' ')
const SIGNED_ASSUMPTION = 'Signed GEX proxy = calls + / puts −. A positioning ASSUMPTION (dealers long the calls and short the puts), not observed dealer gamma: open interest does not show who is long or short.'

const OI_SERIES: StrikeSeries[] = [
  { key: 'call_up', name: 'Calls: OI added (net)', color: CALL_COLOR, right: 'C', stack: 'c', format: count },
  { key: 'call_down', name: 'Calls: OI removed (net)', color: CALL_DOWN_COLOR, right: 'C', stack: 'c', format: count },
  { key: 'put_up', name: 'Puts: OI added (net)', color: PUT_COLOR, right: 'P', stack: 'p', mirror: true, format: count },
  { key: 'put_down', name: 'Puts: OI removed (net)', color: PUT_DOWN_COLOR, right: 'P', stack: 'p', mirror: true, format: count }
]

function gammaSeries(unit: OiGammaUnit, side: OiSide): StrikeSeries[] {
  const format = (value: number | null) => fmtOiGex(value, unit, true)
  const all: StrikeSeries[] = [
    { key: 'call_change', name: 'Calls: Δ gross gamma', color: CALL_COLOR, right: 'C', format },
    { key: 'put_change', name: 'Puts: Δ gross gamma', color: PUT_COLOR, right: 'P', format },
    { key: 'signed_change', name: 'Δ Signed GEX proxy (assumption)', color: NET_COLOR, kind: 'line', format }
  ]
  return side === 'calls' ? all.slice(0, 1) : side === 'puts' ? all.slice(1, 2) : all
}

// Headers wrap (values do not) so the 16-column Top N tables fit a desktop panel without a horizontal scrollbar.
const th = 'px-2 py-1 align-bottom font-medium'
const td = 'px-2 py-1 text-right font-mono whitespace-nowrap'

function ChangeTable({ title, rows, empty, unit }: { title: string; rows: OiChangeRow[]; empty: string; unit: OiGammaUnit }) {
  const gex = (value: number | null, sign = true) => fmtOiGex(value, unit, sign)
  return <div className="min-w-0 overflow-x-auto">
    <table className="w-full min-w-[1180px] text-xs">
      <caption className="pb-1 text-left text-[11px] font-semibold text-foreground">{title}</caption>
      <thead><tr className="text-left text-muted">
        <th className={th}>#</th>
        <th className={th}>Strike</th>
        <th className={th}>C/P</th>
        <th className={th}>Expiry</th>
        <th className={`${th} text-right`}>DTE</th>
        <th className={`${th} text-right`}>Prev OI</th>
        <th className={`${th} text-right`}>Curr OI</th>
        <th className={`${th} text-right`}>Δ OI</th>
        <th className={`${th} text-right`}>Δ %</th>
        <th className={`${th} text-right`} title="Raw IBKR gamma per option, base → current">Γ base → now</th>
        <th className={`${th} text-right`} title="Gross gamma exposure of this contract in the base and current snapshot">Gamma base → now</th>
        <th className={`${th} text-right`}>Δ Gamma</th>
        <th className={`${th} text-right`} title="(OI now − OI base) · today's gamma and futures price">OI-driven</th>
        <th className={`${th} text-right`} title="Base OI · change in gamma per option (gamma and futures price moved)">Repricing</th>
        <th
          className={`${th} text-right`}
          title="Cumulative volume of the current session at the current capture time (intraday). Not the trading behind the OI change."
        >Vol current*</th>
        <th className={`${th} text-right`} title="Cumulative volume of the base snapshot's session at its capture time.">Vol base*</th>
      </tr></thead>
      <tbody>
        {rows.length ? rows.map(row => {
          const ok = row.gamma_status === 'ok'
          const why = ok ? undefined : `Gamma change not compared: ${OI_GAMMA_STATUS_LABELS[row.gamma_status ?? ''] ?? row.gamma_status}`
          return <tr
            key={row.option_con_id}
            className="border-t border-edge"
            title={`${row.local_symbol} · IBKR conId ${row.option_con_id} · F ${row.future_price_base ?? '—'} → ${row.future_price_current ?? '—'}`}
          >
            <td className="px-2 py-1 text-muted">{row.rank}</td>
            <td className="px-2 py-1 font-mono">{fmtStrike(row.strike)}</td>
            <td className="px-2 py-1 font-semibold" style={{ color: row.right === 'C' ? CALL_COLOR : PUT_COLOR }}>{row.right === 'C' ? 'Call' : 'Put'}</td>
            <td className="px-2 py-1 whitespace-nowrap">{optionExpiryLabel(row)}</td>
            <td className={td}>{row.dte}</td>
            <td className={`${td} text-muted`}>{count(row.oi_base)}</td>
            <td className={td}>{count(row.oi_current)}</td>
            <td className={`${td} text-foreground`}>{signed(row.oi_change)}</td>
            <td className={`${td} text-muted`}>{fmtOiPct(row.oi_change_pct, row.flag)}</td>
            <td className={`${td} text-muted`}>{fmtGreek(row.gamma_base)} → {fmtGreek(row.gamma_current)}</td>
            <td className={`${td} text-muted`} title={why}>{ok ? `${gex(row.gex_base, false)} → ${gex(row.gex_current, false)}` : '—'}</td>
            <td className={`${td} text-foreground`} title={why}>{ok ? gex(row.gex_change) : 'n/c'}</td>
            <td className={td}>{ok ? gex(row.gex_change_oi) : '—'}</td>
            <td className={td}>{ok ? gex(row.gex_change_reprice) : '—'}</td>
            <td className={td}>{count(row.volume_current)}</td>
            <td className={`${td} text-muted`}>{count(row.volume_base)}</td>
          </tr>
        }) : <tr><td colSpan={16} className="py-3 text-center text-muted">{empty}</td></tr>}
      </tbody>
    </table>
  </div>
}

function Cell({ label, value, sub, color }: { label: React.ReactNode; value: string; sub?: string; color?: string }) {
  return <div className="rounded-md border border-edge bg-ink/50 px-3 py-2">
    <p className="text-[10px] uppercase tracking-[0.12em] text-muted">
      {color ? <span
        className="mr-1.5 inline-block h-2 w-2 rounded-sm align-middle"
        style={{ background: color }}
      /> : null}
      {label}
    </p>
    <p className="font-mono text-sm text-foreground">{value}</p>
    {sub ? <p className="font-mono text-[11px] text-muted">{sub}</p> : null}
  </div>
}

function GammaTotals({ t, unit, side }: { t: OiChangeTotals; unit: OiGammaUnit; side: OiSide }) {
  if (!t.gamma_compared) return <p className="text-xs text-muted">No contracts qualify for a gamma comparison.</p>
  const gex = (value: number | null, sign = false) => fmtOiGex(value, unit, sign)
  const level = (prefix: 'call' | 'put' | 'gross' | 'signed') => `${gex(t[`${prefix}_gex_base`])} → ${gex(t[`${prefix}_gex_current`])}`
  const split = `OI-driven ${gex(t.gross_gex_change_oi, true)} · repricing ${gex(t.gross_gex_change_reprice, true)}`
  return <div className={`grid grid-cols-2 gap-2 ${side === 'all' ? 'lg:grid-cols-5' : 'lg:grid-cols-3'}`}>
    <Cell label="Gross gamma: Δ (base → now)" value={gex(t.gross_gex_change, true)} sub={level('gross')} />
    <Cell label="Δ split" value={split} sub={`${t.gamma_compared} contracts compared`} />
    {side !== 'puts' && t.call_gamma_compared ? <Cell label="Calls: Δ gross gamma" value={gex(t.call_gex_change, true)} sub={level('call')} color={CALL_COLOR} /> : null}
    {side !== 'calls' && t.put_gamma_compared ? <Cell label="Puts: Δ gross gamma" value={gex(t.put_gex_change, true)} sub={level('put')} color={PUT_COLOR} /> : null}
    {side === 'all' ? <Cell
      label={<SignedLabel hint={SIGNED_ASSUMPTION}>Δ Signed GEX proxy</SignedLabel>}
      value={gex(
        t.signed_gex_change,
        true
      )}
      sub={`${level('signed')} · assumption`}
    /> : null}
  </div>
}

function OiTotals({ t }: { t: OiChangeTotals }) {
  return <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
    <Cell label="Calls OI added / removed" value={t.call_matched ? `+${count(t.call_added)} / −${count(t.call_removed)}` : '—'} color={CALL_COLOR} />
    <Cell label="Puts OI added / removed" value={t.put_matched ? `+${count(t.put_added)} / −${count(t.put_removed)}` : '—'} color={PUT_COLOR} />
    <Cell label="Net OI (matched contracts)" value={`${signed(t.matched ? t.net : null)} · ${t.matched} contracts`} />
    <Cell label="Ended by expiration" value={`${count(t.expired_oi)} OI · ${t.expired_contracts} contracts`} />
  </div>
}

function OiStrikeTip({ row }: { row: StrikeChartRow }) {
  const r = row as StrikeChartRow & { call_net: number | null; put_net: number | null }
  return <div className={tooltipBox}>
    <p className="mb-1 font-medium text-foreground">Strike {fmtStrike(row.strike)}</p>
    <TipRow label={<span style={{ color: CALL_COLOR }}>Calls net Δ OI</span>} value={signed(r.call_net)} />
    <TipRow label={<span style={{ color: PUT_COLOR }}>Puts net Δ OI</span>} value={signed(r.put_net)} />
    <p className="mt-1 max-w-64 text-[11px] text-muted">Puts are drawn below zero only to separate them from calls.</p>
  </div>
}

function GammaStrikeTip({ strike, unit, side }: { strike: OiChangeStrike | undefined; unit: OiGammaUnit; side: OiSide }) {
  if (!strike) return null
  const gex = (value: number | null, sign = false) => fmtOiGex(value, unit, sign)
  const part = (prefix: 'call' | 'put', name: string, color: string) => <>
    <TipRow label={<span style={{ color }}>{name} base → now</span>} value={`${gex(strike[`${prefix}_gex_base`])} → ${gex(strike[`${prefix}_gex_current`])}`} />
    <TipRow
      label={<span style={{ color }}>{name} Δ (OI-driven / repricing)</span>}
      value={`${gex(
        strike[`${prefix}_gex_change`],
        true
      )} (${gex(
        strike[`${prefix}_gex_change_oi`],
        true
      )} / ${gex(
        strike[`${prefix}_gex_change_reprice`],
        true
      )})`}
    />
    <TipRow label={<span style={{ color }}>{name} net Δ OI</span>} value={signed(strike[`${prefix}_net`])} />
  </>
  return <div className={tooltipBox}>
    <p className="mb-1 font-medium text-foreground">Strike {fmtStrike(strike.strike)} · gross gamma</p>
    {side !== 'puts' ? part('call', 'Calls', CALL_COLOR) : null}
    {side !== 'calls' ? part('put', 'Puts', PUT_COLOR) : null}
    {side === 'all' ? <TipRow label="Δ Signed GEX proxy (assumption)" value={gex(strike.signed_gex_change, true)} /> : null}
  </div>
}

function ExpiryTable({ data, selected }: { data: GammaOiChangesResponse; selected: string | null }) {
  const unit = data.requested.unit
  return <div className="overflow-x-auto">
    <table className="w-full min-w-[860px] text-xs">
      <caption className="pb-1 text-left text-[11px] font-semibold text-foreground">OI and gross gamma changes by option expiry (all expiries of {data.future.contract})</caption>
      <thead><tr className="text-left text-muted">
        <th className={th}>Expiry</th><th className={`${th} text-right`}>DTE</th><th className={th}>State</th>
        <th className={`${th} text-right`}>Calls +</th><th className={`${th} text-right`}>Calls −</th>
        <th className={`${th} text-right`}>Puts +</th><th className={`${th} text-right`}>Puts −</th><th className={`${th} text-right`}>Net OI</th>
        <th className={`${th} text-right`}>Δ Gross gamma</th>
        <th className={`${th} text-right`} title="Base OI of contracts whose expiry passed before the current snapshot">Expired OI</th>
        <th className={`${th} text-right`} title="Contracts in the current snapshot without a base observation: not counted as added">No base</th>
      </tr></thead>
      <tbody>{data.expiries.map(e => {
        const key = `${e.option_expiry}:${e.trading_class}`
        const compared = e.matched > 0
        return <tr key={key} className={`border-t border-edge ${selected === key ? 'bg-white/5' : ''}`}>
          <td className="px-2 py-1 whitespace-nowrap">{optionExpiryLabel(e)}</td>
          <td className={td}>{e.dte}</td>
          <td className={`px-2 py-1 whitespace-nowrap ${e.state === 'live' ? 'text-muted' : 'text-amber'}`}>{OI_EXPIRY_STATE_LABELS[e.state] ?? e.state}</td>
          <td className={td}>{e.call_matched ? count(e.call_added) : '—'}</td>
          <td className={td}>{e.call_matched ? count(e.call_removed) : '—'}</td>
          <td className={td}>{e.put_matched ? count(e.put_added) : '—'}</td>
          <td className={td}>{e.put_matched ? count(e.put_removed) : '—'}</td>
          <td className={`${td} text-foreground`}>{compared ? signed(e.net) : '—'}</td>
          <td className={`${td} text-foreground`}>{e.gamma_compared ? fmtOiGex(e.gross_gex_change, unit, true) : '—'}</td>
          <td className={td}>{e.expired_contracts ? count(e.expired_oi) : '—'}</td>
          <td className={`${td} text-muted`}>{e.no_base_contracts || '—'}</td>
        </tr>
      })}</tbody>
    </table>
  </div>
}

/** 0 · Gamma and open-interest changes of the focus contract, matched contract by contract (no sign interpretation). */
export function GammaOiChanges() {
  const g = useGamma()
  const [side, setSide] = useState<OiSide>('all')
  const [unit, setUnit] = useState<OiGammaUnit>('usd_1pct')
  const [sort, setSort] = useState<'gamma' | 'oi'>('gamma')
  const [chart, setChart] = useState<'gamma' | 'oi'>('gamma')
  const [expiryKey, setExpiryKey] = useState(gammaExpiryKey(g.expiry))
  useEffect(() => setExpiryKey(gammaExpiryKey(g.expiry)), [g.expiry])
  const expiry = parseGammaExpiry(expiryKey)
  const listed = !expiry || (g.focusRow?.option_expiries ?? []).some(item => item.option_expiry === expiry.expiry && item.trading_class === expiry.tradingClass)
  const compare = oiCompareParam(g.compare, g.customDate)
  const params = g.focus && compare ? {
    future: g.focus, compare, side, unit, sort, as_of: g.asOf,
    ...(expiry && listed ? { expiry: expiry.expiry, class: expiry.tradingClass } : {})
  } : null
  const query = useGammaQuery('gamma-oi-changes', params)
  const data = query.data
  const compareName = GAMMA_COMPARE_LABELS[g.compare] ?? g.compare

  const controls = <>
    <UpdatingTag loading={query.loading && data != null} />
    <SegmentedControl label="Calls or puts" value={side} onChange={setSide} options={OI_SIDES} />
    <SegmentedControl label="Gamma unit" value={unit} onChange={setUnit} options={OI_GAMMA_UNITS} />
    <select
      aria-label="Option expiry for gamma and OI changes"
      className="max-w-full truncate rounded border border-edge bg-ink px-2 py-1.5 text-xs text-foreground"
      value={listed ? expiryKey : 'all'}
      onChange={event => setExpiryKey(event.target.value)}
    >
      <option value="all">All expirations</option>
      {(g.focusRow?.option_expiries ?? []).map(item => <option
        key={`${item.option_expiry}:${item.trading_class}`}
        value={`${item.option_expiry}:${item.trading_class}`}
      >
        {optionExpiryLabel(item)}
      </option>)}
    </select>
  </>

  let body: React.ReactNode
  if (query.error) body = <ErrorState message={query.error} />
  else if (!compare) body = <NoGamma label="Pick a custom comparison date." />
  else if (!params) body = <NoGamma reason="No contract with options data in this snapshot." />
  else if (!data) body = <LoadingState label="Loading gamma and open-interest changes…" />
  else if (data.status !== 'ok' || !data.totals) body = <>
    <NoGamma
      label={data.status === 'incompatible' ? 'These snapshots cannot be compared (gamma exposure and open interest).' : 'No comparison snapshot for gamma and open interest.'}
      reason={data.reason}
    />
    <SourceNote data={data} />
  </>
  else {
    const t = data.totals
    const u = data.requested.unit
    const scope = expiry && listed ? optionExpiryLabel({ option_expiry: expiry.expiry, trading_class: expiry.tradingClass }) : 'all expirations'
    const F = g.focusRow?.future_price ?? null
    const strikeMap = new Map(data.strikes.map(s => [s.strike, s]))
    const excluded = Object.entries(t.gamma_excluded)
    const sortName = data.requested.sort === 'gamma' ? 'gross gamma' : 'OI'
    body = <>
      <GammaTotals t={t} unit={u} side={side} />
      <OiTotals t={t} />
      <div>
        <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
          <p className="text-[11px] font-semibold text-foreground">{chart === 'gamma' ? 'Daily gross gamma change' : 'Net OI change'} by strike · {scope} · {data.units.gex}</p>
          <SegmentedControl label="Chart" value={chart} onChange={setChart} options={[{ value: 'gamma', label: 'Δ Gamma' }, { value: 'oi', label: 'Δ OI' }]} />
        </div>
        {chart === 'gamma'
          ? <StrikeChart
            rows={inStrikeWindow(gammaChangeBars(data.strikes, side), F, g.window)}
            series={gammaSeries(u, side)}
            futurePrice={F}
            yFormat={value => fmtOiGex(value, u).replace(/ .*/, '')}
            zeroLine
            height={300}
            tooltip={row => <GammaStrikeTip
              strike={strikeMap.get(row.strike)}
              unit={u}
              side={side}
            />}
            emptyLabel="No gamma-comparable contracts in this strike range."
          />
          : <StrikeChart
            rows={inStrikeWindow(
              oiStrikeBars(
                data.strikes,
                side
              ),
              F,
              g.window
            )}
            series={side === 'calls' ? OI_SERIES.slice(
              0,
              2
            ) : side === 'puts' ? OI_SERIES.slice(2) : OI_SERIES}
            futurePrice={F}
            yFormat={value => fmtCount(Math.abs(value))}
            zeroLine
            height={300}
            tooltip={row => <OiStrikeTip row={row} />}
            emptyLabel="No contract-matched OI changes in this strike range."
          />}
        <p className="mt-1 rounded-md border border-edge bg-ink/40 px-3 py-1.5 text-[11px] text-subtle">
          {chart === 'gamma'
            ? <>Bars are the change in <strong>gross</strong> gamma exposure of calls and of puts (every option counts positively): above zero means more
              gamma on that side, not a direction. The line is the change in the Signed GEX proxy (calls − puts), a <strong>positioning assumption</strong>,
              not observed dealer gamma. Only contracts in both snapshots with comparable gamma are included.</>
            : <>Calls are drawn above zero and puts below zero <strong>only to separate them visually</strong>. A put bar below zero does
              <strong> not</strong> mean a bearish trade, a short position or a negative dealer position. Bar height is the size of the net
              change; the darker shade means OI was removed (closed, exercised or assigned), the lighter shade that it was added.</>}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[11px] text-muted">Rank tables by</span>
        <SegmentedControl label="Rank tables by" value={sort} onChange={setSort} options={OI_SORTS} />
      </div>
      <div className="space-y-4">
        <ChangeTable
          unit={u}
          title={`Top ${data.requested.limit} ${sortName} increases`}
          rows={data.increases}
          empty={`No ${sortName} increases on matched contracts.`}
        />
        <ChangeTable
          unit={u}
          title={`Top ${data.requested.limit} ${sortName} decreases`}
          rows={data.decreases}
          empty={`No ${sortName} decreases on matched contracts.`}
        />
      </div>
      <PanelNote>Gamma change = OI-driven part (OI change at today’s gamma and futures price) + repricing (gamma and the futures price moved on the
        base OI); the two add up exactly. {u === 'futures_1usd'
          ? `Futures units: |Γ| · OI · option multiplier / futures multiplier (${data.future.contract} multiplier ${data.future.multiplier ?? '—'}), i.e. futures contracts of delta per $1/bbl move of each option’s own underlying future.`
          : 'USD units: |Γ| · OI · multiplier · F² · 1%, F being each option’s own underlying futures price in that snapshot.'}</PanelNote>
      <PanelNote>A decrease is OI that left the contract: positions closed by both sides, or options exercised / assigned (LO is
        American style). It is not by itself bearish and not customer liquidation. Options that expired between the snapshots
        are never listed as decreases; they appear as “Expired OI” below ({fmtOiGex(t.expired_gex, u)} gross gamma).
        {t.no_base_contracts ? ` ${t.no_base_contracts} contracts (${count(t.no_base_oi)} OI, ${fmtOiGex(
          t.no_base_gex,
          u
        )} gross gamma) have no base observation and are counted neither as added OI nor as a gamma increase.` : ''}
        {t.excluded_oi_missing ? ` ${t.excluded_oi_missing} contracts without OI on one side are excluded.` : ''}
        {excluded.length ? ` Gamma change not compared for ${excluded.map(([why, n]) => `${n} (${OI_GAMMA_STATUS_LABELS[why] ?? why})`).join(', ')}.` : ''}</PanelNote>
      <ExpiryTable data={data} selected={expiry && listed ? expiryKey : null} />
      <SourceNote data={data} />
    </>
  }

  const head = data?.current && data.comparison?.snapshot
    ? `${g.code(data.future.contract)} · ${data.current.trading_date} vs ${data.comparison.snapshot.trading_date} (${compareName}${data.comparison.sessions_spanned && data.comparison.sessions_spanned > 1 ? `, ${data.comparison.sessions_spanned} sessions` : ''}) · same contracts only (IBKR conId)`
    : `${g.code(g.focus)} · vs ${compareName}`
  return <Panel title="Gamma & Open-Interest Changes" subtitle={head} actions={controls}>
    <div className="space-y-3">
      {body}
      {data ? <QualityWarnings quality={data.quality} /> : null}
      {g.focus ? <OiCoverage future={g.focus} asOf={g.asOf} /> : null}
    </div>
  </Panel>
}


/** Daily OI snapshot coverage of the focus contract: what the collector captured, read from stored runs only. */
function OiCoverage({ future, asOf }: { future: string; asOf: string | null | undefined }) {
  const [open, setOpen] = useState(false)
  const [day, setDay] = useState<string | null>(null)
  const query = useGammaQuery('gamma-oi-coverage', open ? { future, days: '10', ...(asOf ? { as_of: asOf } : {}) } : null)
  const data = query.data
  const shown: OiCoverageDay | undefined = data?.days.find(d => d.trading_date === day) ?? data?.days.find(d => d.run_id != null)
  return <details className="text-[11px] text-muted" onToggle={event => setOpen((event.target as HTMLDetailsElement).open)}>
    <summary className="cursor-pointer">Daily OI snapshot coverage (last 10 weekdays) · expected, captured and missing contracts</summary>
    <div className="mt-2 space-y-3">
      {query.error ? <ErrorState message={query.error} /> : !data ? <LoadingState label="Loading OI coverage…" />
        : data.status !== 'ok' ? <NoGamma label="No stored snapshot holds this contract." reason={data.reason} /> : <>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-xs">
              <caption className="pb-1 text-left text-[11px] font-semibold text-foreground">{data.future.contract}: latest snapshot of each trading date (click a row for its expiries)</caption>
              <thead><tr className="text-left text-muted">
                <th className={th}>Trading date</th>
                <th className={th} title={data.definitions.oi_trading_date}>OI of session</th>
                <th className={th}>Run</th>
                <th className={`${th} text-right`}>Expiries collected</th>
                <th className={`${th} text-right`} title={data.definitions.expected}>Expected</th>
                <th
                  className={`${th} text-right`}
                  title={data.definitions.captured}
                >Captured (OI)</th>
                <th
                  className={`${th} text-right`}
                  title={data.definitions.missing}
                >Missing</th>
                <th className={`${th} text-right`}>Coverage</th>
              </tr></thead>
              <tbody>{data.days.map(d => <tr
                key={d.trading_date}
                onClick={() => d.run_id != null && setDay(d.trading_date)}
                className={`border-t border-edge ${d.run_id != null ? 'cursor-pointer hover:bg-hover' : ''} ${shown?.trading_date === d.trading_date ? 'bg-white/5' : ''}`}
              >
                <td className="px-2 py-1 font-mono">{d.trading_date}</td>
                <td
                  className="px-2 py-1 font-mono text-muted"
                  title={d.state === 'holiday' ? data.definitions.holiday : undefined}
                >
                  {d.oi_trading_date ?? '—'}
                </td>
                <td className="px-2 py-1 whitespace-nowrap">
                  {d.state === 'holiday' ? <span
                    className="text-muted"
                    title={data.definitions.holiday}
                  >CME holiday ({holidayName(d.holiday)}) · no session</span>
                  : d.run_id == null ? <span className="text-amber">no snapshot</span> : <>#{d.run_id} · {d.captured_at ? utcMinute(d.captured_at) : '—'}{d.full_chain ? '' : <span className="text-amber"> · narrowed</span>}</>}
                </td>
                <td className={`${td} ${d.state === 'partial' ? 'text-amber' : ''}`}>
                  {d.run_id == null ? '—' : `${d.collected_expiries} / ${d.expected_expiries}`}
                </td>
                <td className={td}>{count(d.expected)}</td>
                <td className={td}>{d.run_id == null ? '—' : count(d.captured)}</td>
                <td className={td}>{count(d.missing)}</td>
                <td className={`${td} text-foreground`}>{share(d.coverage)}</td>
              </tr>)}</tbody>
            </table>
          </div>
          {shown ? <div className="overflow-x-auto">
            <table className="w-full min-w-[620px] text-xs">
              <caption className="pb-1 text-left text-[11px] font-semibold text-foreground">Coverage by expiry · {shown.trading_date} (run {shown.run_id}, OI of session {shown.oi_trading_date})</caption>
              <thead><tr className="text-left text-muted">
                <th className={th}>Expiry</th>
                <th className={`${th} text-right`}>DTE</th>
                <th className={th}>State</th>
                <th className={`${th} text-right`}>Expected</th>
                <th className={`${th} text-right`}>Requested</th>
                <th className={`${th} text-right`}>Captured (OI)</th>
                <th className={`${th} text-right`}>Missing</th>
                <th className={`${th} text-right`}>Coverage</th>
              </tr></thead>
              <tbody>{shown.expiries.map(e => <tr key={`${e.option_expiry}:${e.trading_class}`} className="border-t border-edge">
                <td className="px-2 py-1 whitespace-nowrap">{optionExpiryLabel(e)}</td>
                <td className={td}>{e.dte}</td>
                <td className={`px-2 py-1 whitespace-nowrap ${e.state === 'collected' ? 'text-muted' : 'text-amber'}`}>
                  {e.state === 'collected' ? 'Collected' : 'Not collected'}
                </td>
                <td className={td}>{count(e.expected)}</td>
                <td className={`${td} text-muted`}>{count(e.requested)}</td>
                <td className={td}>{count(e.captured)}</td>
                <td className={td}>{count(e.missing)}</td>
                <td className={`${td} text-foreground`}>{share(e.coverage)}</td>
              </tr>)}</tbody>
            </table>
          </div> : null}
          <p>Missing contracts were not collected or arrived without an OI value: they are never counted as zero OI and never as closed positions,
            and the OI-change tables leave them out. “No snapshot”: {data.definitions.no_snapshot}.
            {data.definitions.holiday ? <> “CME holiday”: {data.definitions.holiday}.</> : null}</p>
        </>}
    </div>
  </details>
}

function SourceNote({ data }: { data: GammaOiChangesResponse }) {
  const snap = data.comparison?.snapshot
  return <details className="text-[11px] text-muted">
    <summary className="cursor-pointer">Source and update time · current {data.current ? utcMinute(data.current.captured_at) : '—'} · base {snap ? utcMinute(snap.captured_at) : '—'}</summary>
    <ul className="mt-1 list-disc space-y-0.5 pl-5">
      <li>{data.source.provider}; {data.source.exchange}.</li>
      <li>{data.source.publication}</li>
      <li>Gamma: IBKR option model gamma of each snapshot ({data.units.gamma}). A contract's gamma change is compared only when both sides used the same gamma computation, multipliers and underlying future.</li>
      <li>Current snapshot: trading date {data.current?.trading_date ?? '—'}, captured {data.current ? utcMinute(data.current.captured_at) : '—'} (run {data.current?.run_id ?? '—'}).
        Base snapshot: trading date {snap?.trading_date ?? '—'}, captured {snap ? utcMinute(snap.captured_at) : '—'} (run {snap?.run_id ?? '—'}{snap && !snap.full_chain ? ', narrowed run' : ''}).</li>
      <li>OI belongs to the session before each snapshot's trading date: current {data.compatibility?.current_oi_trading_date ?? '—'}, base {data.compatibility?.base_oi_trading_date ?? '—'}.
        A comparison requires an earlier capture and an earlier exchange OI session.</li>
      <li>{data.source.volume}</li>
      <li>{data.positioning_note}</li>
    </ul>
  </details>
}
