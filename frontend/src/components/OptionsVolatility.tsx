import { useMemo, useState } from 'react'
import { useApi } from '../hooks/useApi'
import { ErrorState, LoadingState, NoData } from './LoadingState'
import { PageHeader } from './PageHeader'
import { SegmentedControl } from './Controls'
import { TimeSeriesChart } from './TimeSeriesChart'
import { compareOffsets, contractHistory, curveAt, dailyHistoryRows, flagLabels, hasSeries, metricStatus, termStructureRows, volPoints, type CompareKey } from '../lib/optionsVolatility'
import type { RealizedVolatility, VolatilityContract, VolatilityCurveResponse, VolatilityHistoryResponse, VolatilityMetrics, VolatilityQuality, VolatilitySkew } from '../types/options'
import { DataFreshness } from './DataFreshness'
import { OptionsIvRrCompass } from './options/OptionsIvRrCompass'
import { fetchJson } from '../lib/http.ts'
import { percent } from '../lib/numbers'

async function load<T>(path: string, signal?: AbortSignal): Promise<T> {
  return fetchJson<T>(path, { signal, cache: 'no-store', failure: 'Options volatility unavailable' })
}

const panel = 'rounded-xl border border-edge bg-panel p-5 space-y-4'
const qualityStyle: Record<VolatilityQuality, string> = { good: 'text-positive', degraded: 'text-amber', invalid: 'text-negative' }
const HELP = {
  iv: 'Model-free IV: annualized implied volatility from now until this contract’s option expiration, from the full OTM option strip (model-free variance).',
  forward: 'Forward IV isolates the volatility implied between consecutive futures-option expirations. The first contract’s forward starts now.',
  atm: 'ATM IV: Black-76 implied volatility of our own option midpoints at the strikes around the futures price.',
  rv: 'Realized volatility: daily settlement log returns of this same futures contract (never across a roll), sample SD × √252, percent. Uses settlements before the IV trading date and needs consecutive CME sessions.',
  spread: 'ATM IV − RV20, in vol points. Positive: options price more movement than the contract has realized over 20 sessions (premium sellers are paid above recent realized).',
  rank: 'Computed on the 30-day constant-maturity ATM IV (one daily value per trading date: the last calculation). Rank = (IV − min) / (max − min); percentile = share of days below the current value (ties count half).',
  rr: 'Risk reversal = IV(25Δ call) − IV(25Δ put), vol points. Negative: puts richer than calls (downside skew); positive: calls richer (upside skew). 25Δ = Black-76 forward delta, OTM options only, IV interpolated in delta, never extrapolated.',
  fly: 'Butterfly = (IV(25Δ call) + IV(25Δ put)) / 2 − ATM IV, vol points. Positive: wings richer than ATM (smile convexity).',
  vov: 'Vol-of-vol: SD of daily log changes of the 30-day ATM IV × √252 (percent); the daily figure is the SD of daily changes in vol points.'
}

function Help({ text }: { text: string }) {
  return <span
    title={text}
    aria-label={text}
    role="img"
    className="ml-1 inline-flex h-4 w-4 cursor-help items-center justify-center rounded-full border border-edge text-[9px] text-muted"
  >?</span>
}

function Quality({ row }: { row: Pick<VolatilityContract, 'quality' | 'flags'> }) {
  const flags = flagLabels(row.flags)
  return <span
    className={qualityStyle[row.quality]}
    title={flags.join(' · ') || undefined}
  >
    {row.quality}
    {flags.length ? <span className="ml-1 text-muted">· {flags.join(', ')}</span> : null}
  </span>
}

function CurveTable({ contracts }: { contracts: VolatilityContract[] }) {
  const number = (value: number | null, digits: number) => value == null ? '—' : value.toFixed(digits)
  return <div className="overflow-x-auto"><table className="w-full text-left text-xs">
    <thead className="text-muted"><tr>
      <th className="p-2">Contract</th>
      <th className="p-2">Futures expiry</th>
      <th className="p-2">Option expiry</th>
      <th className="p-2 text-right">DTE</th>
      <th className="p-2 text-right">Future</th>
      <th className="p-2 text-right">Model-free IV<Help text={HELP.iv} /></th>
      <th className="p-2 text-right">ATM IV<Help text={HELP.atm} /></th>
      <th className="p-2 text-right">Forward IV<Help text={HELP.forward} /></th>
      <th className="p-2 text-right">RV20<Help text={HELP.rv} /></th>
      <th className="p-2 text-right">IV − RV20<Help text={HELP.spread} /></th>
      <th className="p-2 text-right">25Δ RR<Help text={HELP.rr} /></th>
      <th className="p-2 text-right">25Δ fly<Help text={HELP.fly} /></th>
      <th className="p-2 text-right">Strikes used</th>
      <th className="p-2">Quality</th>
    </tr></thead>
    <tbody>{contracts.map(row => {
      const invalid = row.quality === 'invalid'
      return <tr key={row.contract} className="border-t border-edge">
        <td className="p-2 font-semibold">{row.contract}</td>
        <td className="p-2 text-muted">{row.expiry || '—'}</td>
        <td className="p-2 text-muted">{row.optionClass} {row.optionExpiry}</td>
        <td className="p-2 text-right font-mono">{number(row.dte, 1)}</td>
        <td
          className="p-2 text-right font-mono"
          title={row.futurePriceSource === 'midpoint' ? `Bid ${row.futureBid} / ask ${row.futureAsk}` : `Fallback: ${row.futurePriceSource || 'none'}`}
        >
          {number(
            row.futurePrice,
            2
          )}
        </td>
        <td className="p-2 text-right font-mono">{invalid ? '—' : percent(row.impliedVolatility)}</td>
        <td className="p-2 text-right font-mono">{invalid ? '—' : percent(row.atmVolatility)}</td>
        <td
          className="p-2 text-right font-mono"
          title={row.forwardFrom ? `${row.forwardFrom} → ${row.contract}${row.forwardStatus && row.forwardStatus !== 'ok' ? ` · ${row.forwardStatus.replaceAll(
            '_',
            ' '
          )}` : ''}` : undefined}
        >
          {row.forwardQuality === 'invalid' ? '—' : percent(row.forwardVolatility)}
        </td>
        <td
          className="p-2 text-right font-mono"
          title={row.realized?.rv20?.status === 'ok' ? undefined : metricStatus(row.realized?.rv20)}
        >
          {rvText(row.realized?.rv20)}
        </td>
        <td className="p-2 text-right font-mono">{volPoints(row.ivRvSpread)}</td>
        <td
          className={`p-2 text-right font-mono ${skewDegraded(row.skew) ? 'text-amber' : ''}`}
          title={skewTitle(row.skew)}
        >
          {volPoints(row.skew?.riskReversal)}
        </td>
        <td
          className={`p-2 text-right font-mono ${skewDegraded(row.skew) ? 'text-amber' : ''}`}
          title={skewTitle(row.skew)}
        >
          {volPoints(row.skew?.butterfly)}
        </td>
        <td
          className="p-2 text-right font-mono"
          title={`${row.strikesQuoted} quoted of ${row.strikesRetrieved} retrieved${row.strikesListed ? ` (${row.strikesListed} listed)` : ''}${row.putShare != null ? ` · put variance ${row.putShare.toFixed(0)}% / call ${row.callShare?.toFixed(0)}%` : ''}`}
        >
          {row.strikesUsed}
        </td>
        <td className="p-2"><Quality row={row} /></td>
      </tr>
    })}</tbody>
  </table></div>
}

const rvText = (rv: RealizedVolatility | undefined) => rv?.status === 'ok' ? percent(rv.value) : '—'

function skewDegraded(skew: VolatilitySkew | undefined) {
  return skew?.quality === 'degraded' && skew.riskReversal != null
}

function skewTitle(skew: VolatilitySkew | undefined) {
  if (!skew) return undefined
  const sides = `25Δ put ${percent(skew.putIv)} · 25Δ call ${percent(skew.callIv)} · ATM ${percent(skew.atmIv)}${skewDegraded(skew) ? ' · from a degraded IV curve' : ''}`
  return skew.status === 'ok' ? sides : `${metricStatus(skew)}${skew.putStatus && skew.putStatus !== 'ok' ? ` · put: ${metricStatus({ status: skew.putStatus })}` : ''}${skew.callStatus && skew.callStatus !== 'ok' ? ` · call: ${metricStatus({ status: skew.callStatus })}` : ''} · ${sides}`
}

/** One overview tile. `missing` explains an absent value instead of showing a fake number. */
function Stat({ label, value, sub, help, missing }: { label: string; value: string | null; sub?: string; help?: string; missing?: string }) {
  return <div className="rounded-lg border border-edge bg-ink/40 p-3">
    <p className="text-xs text-muted">{label}{help && <Help text={help} />}</p>
    {value == null || value === '—'
      ? <p className="mt-1 text-sm text-amber">{missing || '—'}</p>
      : <p className="mt-1 font-mono text-xl text-white">{value}</p>}
    {sub && <p className="mt-0.5 text-xs text-muted">{sub}</p>}
  </div>
}

function VolatilityOverview({ metrics }: { metrics: VolatilityMetrics }) {
  const windows = metrics.ivRank?.windows || []
  const [windowId, setWindowId] = useState(windows[0]?.id || '1y')
  const rank = windows.find(item => item.id === windowId) || windows[0]
  const overview = metrics.overview
  if (!overview) return <section className={panel}>
    <h2 className="font-semibold">Volatility overview</h2>
    <DataFreshness sources={['options']} />
    <NoData label="No futures contract with enough days to its option expiry in the latest curve." />
  </section>
  const rv = overview.realized[`rv${overview.rvReference}`]
  const cm = metrics.constantMaturity
  const vov = metrics.volOfVol
  const rankSub = rank ? `${rank.label}${rank.status === 'ok' ? ` · ${rank.observations} days from ${rank.start}` : ''} · 30D ATM IV ${percent(rank.current)}` : undefined
  const ovxRank = metrics.ovx.ranks?.find(item => item.id === rank?.id)
  const ovxBenchmark = ovxRank?.status === 'ok' && ovxRank.percentile != null && ovxRank.rank != null
    ? `OVX benchmark (USO options): ${rank?.label.toLowerCase()} percentile ${ovxRank.percentile.toFixed(0)}, rank ${ovxRank.rank.toFixed(0)}` : null
  const backfill = metrics.settlements?.backfill
  return <section className={panel}>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 className="font-semibold">Volatility overview</h2>
        <DataFreshness sources={['options']} />
        <p
          className="text-xs text-muted"
          title={metrics.focusRule}
        >{overview.contract} · options LO {overview.optionExpiry} · {overview.dte.toFixed(1)} DTE · {overview.quality}</p>
      </div>
      {windows.length > 1 && <SegmentedControl value={rank?.id || windowId} onChange={setWindowId} label="IV rank/percentile history window"
        options={windows.map(item => ({ value: item.id, label: item.label }))} />}
    </div>
    <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
      <Stat label="CL contract" value={overview.contract} sub={`LO ${overview.optionExpiry} · ${overview.dte.toFixed(1)} DTE`} help={metrics.focusRule} />
      <Stat
        label="ATM IV"
        value={percent(overview.atmIv)}
        sub={`Model-free ${percent(overview.vixStyleIv)}`}
        help={HELP.atm}
        missing="Unreliable calculation"
      />
      <Stat
        label={`RV${overview.rvReference}`}
        value={rvText(rv)}
        sub={rv?.end ? `settlements to ${rv.end}${rv.backfilled ? ` · ${rv.backfilled} from IBKR bars` : ''}` : undefined}
        help={HELP.rv}
        missing={metricStatus(rv)}
      />
      <Stat
        label={`IV − RV${overview.rvReference}`}
        value={overview.ivRvSpread == null ? null : volPoints(overview.ivRvSpread)}
        sub={overview.ivRvRatio != null ? `IV / RV ${overview.ivRvRatio.toFixed(2)}×` : undefined}
        help={HELP.spread}
        missing={rv?.status === 'ok' ? 'No ATM IV' : `Needs RV${overview.rvReference}`}
      />
      <Stat
        label="IV percentile"
        value={rank?.status !== 'ok' || rank.percentile == null ? null : rank.percentile.toFixed(0)}
        sub={rank?.status !== 'ok' && ovxBenchmark ? ovxBenchmark : rankSub}
        help={HELP.rank}
        missing={metricStatus(rank)}
      />
      <Stat
        label="IV rank"
        value={rank?.status !== 'ok' || rank.rank == null ? null : rank.rank.toFixed(0)}
        sub={rank?.min != null ? `range ${percent(rank.min)} – ${percent(rank.max)}` : rankSub}
        help={HELP.rank}
        missing={metricStatus(rank)}
      />
      <Stat
        label="25Δ risk reversal"
        value={overview.skew.riskReversal == null ? null : volPoints(overview.skew.riskReversal)}
        sub={`call ${percent(overview.skew.callIv)} · put ${percent(overview.skew.putIv)}${skewDegraded(overview.skew) ? ' · degraded curve' : ''}`}
        help={HELP.rr}
        missing={metricStatus(overview.skew)}
      />
      <Stat
        label="25Δ butterfly"
        value={overview.skew.butterfly == null ? null : volPoints(overview.skew.butterfly)}
        sub={`ATM ${percent(overview.skew.atmIv)}${skewDegraded(overview.skew) ? ' · degraded curve' : ''}`}
        help={HELP.fly}
        missing={metricStatus(overview.skew)}
      />
    </div>
    <div className="grid gap-3 text-xs md:grid-cols-2">
      <div className="rounded-lg border border-edge p-3">
        <p className="mb-2 text-muted">Realized volatility · {overview.contract}<Help text={HELP.rv} /></p>
        <div className="grid grid-cols-4 gap-2">{Object.entries(overview.realized).map(([key, item]) =>
          <div
            key={key}
            title={item.status === 'ok' ? `${item.start} → ${item.end}${item.backfilled ? ` · ${item.backfilled} sessions filled from verified IBKR daily bars` : ''}` : metricStatus(item)}
          >
            <p className="text-muted">{key.toUpperCase()}</p>
            <p className={`font-mono ${item.status === 'ok' ? 'text-white' : 'text-amber'}`}>
              {item.status === 'ok' ? percent(item.value) : `— ${item.observations}/${item.required}`}
            </p>
          </div>)}</div>
        {backfill && <p
          className="mt-2 text-muted"
          title="Missing settlement sessions are filled from IBKR daily bars only when their closes match every overlapping stored settlement; stored settlements always win."
        >
          IBKR gap fill: {backfill.status === 'ok' ? `verified (${backfill.basis}, ${backfill.verification?.overlap ?? 0} matching settlements)` : backfill.status === 'unverified' ? `not used: bar closes do not match settlements${backfill.verification?.maxDifference != null ? ` (max diff ${backfill.verification.maxDifference.toFixed(2)})` : ''}` : metricStatus(backfill)} · last attempt {backfill.attemptedAt.slice(
            0,
            10
          )}</p>}
      </div>
      <div className="rounded-lg border border-edge p-3 space-y-1">
        <p><span className="text-muted">30-day ATM IV </span><span className="font-mono">{percent(cm?.atmIv.value)}</span>
          <span className="text-muted"> · Model-free </span><span className="font-mono">{percent(cm?.vixStyleIv.value)}</span>
          {cm?.atmIv.flags.includes('flat_short_end') && <span className="text-muted"> · held flat from the {cm.atmIv.legs[0]?.toFixed(0)}-day expiry</span>}
          {cm && cm.atmIv.status !== 'ok' && <span className="text-amber"> · {metricStatus(cm.atmIv)}</span>}</p>
        <p>
          <span className="text-muted">Vol-of-vol{vov ? ` (${vov.window}d)` : ''}<Help text={HELP.vov} /> </span>
          <span className="text-muted">ATM </span>
          {vov?.status === 'ok' ? <span className="font-mono">{percent(vov.value)} · {vov.points?.toFixed(2)} vp/day</span> : <span className="text-amber">
            {metricStatus(vov)}
          </span>}
          <span className="text-muted"> · Model-free </span>
          {vov?.vixStyle?.status === 'ok' ? <span className="font-mono">{percent(vov.vixStyle.value)} · {vov.vixStyle.points?.toFixed(2)} vp/day</span> : <span className="text-amber">
            {metricStatus(vov?.vixStyle)}
          </span>}
        </p>
        <p>
          <span className="text-muted">OVX (external, USO options) </span>
          {metrics.ovx.status === 'available' ? <span className="font-mono">{metrics.ovx.value?.toFixed(2)} <span className="text-muted">
            {metrics.ovx.date}
            {ovxRank?.status === 'ok' && ovxRank.percentile != null ? ` · ${rank?.label.toLowerCase()} percentile ${ovxRank.percentile.toFixed(0)}` : ''}
          </span></span> : <span className="text-muted">
            {metrics.ovx.detail || metricStatus(metrics.ovx)}
          </span>}
        </p>
      </div>
    </div>
  </section>
}

function DailyHistory({ metrics }: { metrics: VolatilityMetrics }) {
  const rows = useMemo(() => dailyHistoryRows(metrics.daily), [metrics.daily])
  const series = [
    { key: 'atm', name: 'ATM IV (overview contract)', color: '#a78bfa' },
    { key: 'rv', name: 'RV20 (same contract)', color: '#34d399' },
    { key: 'spread', name: 'IV − RV20 (right axis)', color: '#f5b942', type: 'bar' as const, fillOpacity: 0.45, yAxisId: 'right' as const },
    { key: 'atm30', name: '30-day ATM IV', color: '#4cc9f0', dashed: true },
    { key: 'ovx', name: 'OVX (USO options, external)', color: '#94a3b8', dashed: true }
  ].filter(item => hasSeries(rows, item.key))
  return <section className={panel}>
    <h2 className="font-semibold">Implied vs realized volatility</h2>
    <DataFreshness sources={['options', 'ibkr_futures_history']} />
    {rows.length < 2 || !series.length ? <NoData label={`Daily history builds up from one calculation per trading date (${rows.length} so far); RV needs ${metrics.overview?.realized?.rv20?.required ?? 21} consecutive settlements.`} /> :
      <TimeSeriesChart
        data={rows}
        unit="%"
        rightUnit={series.some(item => item.key === 'spread') ? 'vol pts' : undefined}
        rightZero
        lineType="linear"
        height={340}
        zeroLine
        series={series}
      />}
    <p className="text-xs text-muted">One point per trading date (its last calculation). The overview contract rolls when its options get within a week of
      expiry. Days without a reliable value are gaps; series without any data are hidden.{metrics.ovx.status !== 'available' ? ` OVX: ${metrics.ovx.detail || metricStatus(metrics.ovx)}.` : ''}</p>
  </section>
}

function ContractHistory({ contracts, history }: { contracts: VolatilityContract[]; history: VolatilityHistoryResponse | null }) {
  const [selected, setSelected] = useState('')
  const contract = contracts.find(row => row.contract === selected)?.contract || contracts[0]?.contract || ''
  const points = useMemo(() => history ? contractHistory(history.history, contract) : [], [history, contract])
  return <section className={panel}>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="font-semibold">Implied volatility history</h2>
      <DataFreshness sources={['options']} />
      <select
        aria-label="Futures contract"
        className="rounded border border-edge bg-ink p-2 text-sm"
        value={contract}
        onChange={event => setSelected(event.target.value)}
      >
        {contracts.map(row => <option key={row.contract} value={row.contract}>{row.contract}</option>)}
      </select>
    </div>
    {points.length < 2 ? <NoData label="History builds up as sync_options.py runs; at least two calculations are needed." /> :
      <TimeSeriesChart data={points} unit="%" numericTimeAxis lineType="linear" height={320} series={[
        { key: 'iv', name: `${contract} model-free IV`, color: '#4cc9f0' },
        { key: 'forward', name: 'Forward IV (into this expiry)', color: '#f5b942' },
        { key: 'atm', name: 'ATM IV', color: '#a78bfa', dashed: true }
      ]} />}
    <p className="text-xs text-muted">Every calculation of the latest days; earlier days keep the last calculation per trading date. Gaps are calculations that were not reliable.</p>
  </section>
}

/** `embedded`: rendered under the IV smile on the Options Flow Volatility page (no page header). */
export function OptionsVolatility({ embedded = false }: { embedded?: boolean }) {
  const [compare, setCompare] = useState<CompareKey>('none')
  const curve = useApi(signal => load<VolatilityCurveResponse>('/api/options/volatility', signal))
  const history = useApi(signal => load<VolatilityHistoryResponse>('/api/options/volatility/history', signal))
  if (curve.loading) return <LoadingState label="Loading WTI implied volatility…" />
  if (curve.error || !curve.data) return <ErrorState message={curve.error || 'Options volatility unavailable'} />
  const data = curve.data
  if (data.status !== 'available' || !data.latest) {
    return <div className="space-y-5">
      {embedded ? <h2 className="text-lg font-semibold text-white">WTI Implied Volatility Term Structure</h2> : <PageHeader
        eyebrow="Options Flow · Volatility"
        title="WTI Implied Volatility Term Structure"
        subtitle="Model-free implied volatility per CL futures contract from live IBKR futures-option quotes."
      />}
      <section className={panel}>
        <p className="text-sm">
          {data.status === 'unavailable' ? data.detail : 'No reliable volatility curve has been calculated yet.'}
        </p>
        {data.status === 'available' && data.lastAttempt?.error && <p className="text-sm text-amber">Last attempt {data.lastAttempt.calculatedAt}: {data.lastAttempt.error}</p>}
      </section>
    </div>
  }
  const latest = data.latest
  const target = Date.parse(latest.timestamp) - compareOffsets[compare]
  const earlier = compare !== 'none' && history.data ? curveAt(history.data.history, target) : null
  const rows = termStructureRows(latest.contracts, compare === 'none' ? null : earlier)
  const counts = latest.contracts.reduce<Record<string, number>>((acc, row) => ({ ...acc, [row.quality]: (acc[row.quality] || 0) + 1 }), {})
  const failedAfter = data.lastAttempt && data.lastAttempt.runId !== latest.runId && data.lastAttempt.status === 'failed'
  const rate = latest.contracts.find(row => row.rate != null)
  const metrics = data.metrics
  const utcTime = (value: string | null) => value ? value.replace('T', ' ').slice(0, 16) : '—'
  return <div className="space-y-5">
    {embedded
      ? <div>
        <h2 className="text-lg font-semibold text-white">WTI Implied Volatility Term Structure</h2>
          <p className="text-xs text-muted">{data.name} · model-free implied variance across CL futures contracts ({latest.contracts[0]?.optionClass || 'LO'}) · as of {latest.timestamp.replace(
          'T',
          ' '
        ).slice(
          0,
          16
        )} UTC</p>
      </div>
      : <PageHeader
        eyebrow="Options Flow · Volatility"
        title="WTI Implied Volatility Term Structure"
          subtitle={`${data.name} · model-free implied variance from CL futures options (${latest.contracts[0]?.optionClass || 'LO'}) · as of ${latest.timestamp.replace(
          'T',
          ' '
        ).slice(
          0,
          16
        )} UTC`}
      />}
    {metrics?.status === 'ok' && <VolatilityOverview metrics={metrics} />}
    {metrics?.compass?.status === 'ok' && <OptionsIvRrCompass compass={metrics.compass} daily={metrics.daily} />}
    <section className={panel}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm">
          <span
            className={data.freshness === 'current' ? 'text-positive' : 'text-amber'}
            title={data.freshnessRule}
          >
            {data.freshness === 'current' ? 'Current' : `Stale · no calculation in the ${data.lastDueWindow?.name.replace(
              '_',
              '-'
            ) ?? 'last'} window`}
          </span>
          <span className="text-muted"> · observed {utcTime(data.lastObservationAt)} · last collection {utcTime(data.lastCollectionAt)} · next expected {data.nextExpected ? `${utcTime(data.nextExpected.start)}–${utcTime(data.nextExpected.end).slice(-5)}` : '—'} UTC</span>
          <span className="text-muted"> · {latest.status} · {Object.entries(counts).map(([quality, count]) => `${count} ${quality}`).join(', ')}</span>
          {failedAfter && <span className="text-amber"> · Latest attempt failed: {data.lastAttempt?.error}</span>}
        </p>
        <SegmentedControl value={compare} onChange={setCompare} label="Compare with earlier curve" options={[
          { value: 'none', label: 'Latest' }, { value: '1D', label: 'vs 1D' }, { value: '1W', label: 'vs 1W' }
        ]} />
      </div>
      {compare !== 'none' && !earlier && <p className="text-xs text-muted">
        {history.loading ? 'Loading earlier curves…' : history.error ? `History unavailable: ${history.error}` : `No stored curve ${compare} before the latest calculation.`}
      </p>}
      <TimeSeriesChart data={rows} unit="%" xLabelMode="category" lineType="linear" showDots height={380} series={[
        { key: 'iv', name: 'Model-free IV', color: '#4cc9f0' },
        { key: 'forward', name: 'Forward IV', color: '#f5b942' },
        { key: 'atm', name: 'ATM IV', color: '#a78bfa', dashed: true },
        ...(earlier ? [{ key: 'compare', name: `Model-free IV · ${earlier.timestamp.slice(0, 16).replace('T', ' ')}`, color: '#94a3b8', dashed: true }] : [])
      ]} />
      <p className="text-xs text-muted">Model-free IV<Help text={HELP.iv} /> · Forward IV<Help text={HELP.forward} /> · ATM IV<Help text={HELP.atm} /> · Annualized, percent. Unreliable calculations are left blank.</p>
      <CurveTable contracts={latest.contracts} />
    </section>
    {metrics && <DailyHistory metrics={metrics} />}
    <ContractHistory contracts={latest.contracts} history={history.data} />
    <p className="text-xs text-muted">Model-free implied volatility from NYMEX LO options, computed with the Cboe VIX white-paper variance formula; not the
      official Cboe OVX (which uses USO ETF options). NYMEX LO options are American-style while the variance formula
      assumes European options, so values carry a small upward bias.
      {rate && ` Rate ${(100 * (rate.rate || 0)).toFixed(2)}% (${rate.rateSource}).`} Method {data.methodVersion}.</p>
  </div>
}
