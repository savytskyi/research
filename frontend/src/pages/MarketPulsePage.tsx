import { PageHeader } from '../components/PageHeader'
import { PluginSlot } from '../plugins/PluginView'
import { Chip, Panel } from '../components/pulse/panel'
import { RiskPulseContext } from '../components/RiskPulseContext'
import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { PULSE_MOVED, panelPlacement, subjectPath } from '../config/navigation'
import { positioningLink } from '../lib/specPositioning'
import { RowsChart, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { useMarketPulse } from '../hooks/useMarketPulse'
import { compactNumber, formatDate } from '../../shared/lib/format'
import {
  catalystDate, catalystWhen, HORIZON_OPTIONS, horizonFromSearch, implicationTone, LAYER_LABEL, signedPercent, TONE_TEXT, type Tone
} from '../lib/marketPulse'
import { classTone } from '../lib/tradingSignals'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { ReadingsTable } from '../components/ReadingsPanel'
import type {
  Catalyst, EvidenceLayer, EvidencePoint, EvidenceRef, HorizonImplication, MarketPulseResponse, PulseChange, PulseFactor, PulseHorizon, Statement
} from '../../shared/types/marketPulse'

// Market Pulse homepage. Every reading, vote and catalyst comes from /api/market-pulse; this page
// only lays it out. Directional words always sit next to the evidence links they came from.

const TIER_DOT = { high: 'bg-negative', medium: 'bg-amber', low: 'bg-line' } as const

function Refs({ refs }: { refs: EvidenceRef[] }) {
  if (!refs.length) return null
  return <span className="text-[11px] text-muted">
    {refs.map((r, i) => <span key={r.id}>
      {i ? ' · ' : ''}
      <Link
        to={r.link}
        className="text-accent-text hover:underline"
      >
        {r.label}
      </Link>
    </span>)}
  </span>
}

function useNow(intervalMs = 30_000) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs)
    return () => clearInterval(timer)
  }, [intervalMs])
  return now
}

export function MarketPulsePage() {
  const [params, setParams] = useSearchParams()
  const horizon = horizonFromSearch(params.get('h'))
  const setParamsRef = useRef(setParams)
  useEffect(() => {
    setParamsRef.current = setParams
  }, [setParams])
  // Changes ?h only; every other parameter (positioning report, coverage, market, chart) and the hash stay.
  const setHorizon = useCallback((value: PulseHorizon) => setParamsRef.current(previous => {
    const next = new URLSearchParams(previous)
    if (value === 'swing') next.delete('h')
    else next.set('h', value)
    return next
  }, { replace: true, preventScrollReset: true }), [])
  return <MarketPulseBody horizon={horizon} setHorizon={setHorizon} />
}

const MarketPulseBody = memo(function MarketPulseBody({ horizon, setHorizon }: { horizon: PulseHorizon; setHorizon: (value: PulseHorizon) => void }) {
  const pulse = useMarketPulse(horizon)

  const header = (
    <PageHeader
      title="What is moving the oil market"
      subtitle="Ranked changes since each source's previous release, the evidence on both sides, and what to watch next. Readings come from the saved assessment and the market signals engine; nothing here is a forecast or a recommendation."
      actions={<div className="flex flex-wrap items-center gap-2">
        {pulse.data?.wti ? <WtiChip data={pulse.data} /> : null}
        <div role="group" aria-label="Analysis horizon" className="inline-flex rounded-lg border border-edge bg-panel p-0.5">
          {HORIZON_OPTIONS.map(option => <button
            key={option.value}
            type="button"
            title={option.title}
            aria-pressed={horizon === option.value}
            onClick={() => setHorizon(option.value)}
            className={`rounded-md px-3 py-1.5 text-xs font-semibold transition ${horizon === option.value ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}
          >
            {option.label}
          </button>)}
        </div>
        {pulse.refreshing && pulse.data ? <span role="status" className="text-xs text-muted">Computing a fresh summary…</span> : null}
      </div>}
    />
  )
  const data = pulse.data
  const failure = !pulse.loading && !data ? pulse.error || 'No Market Pulse returned' : null

  return (
    <div className="space-y-4">
      {header}
      {data && (pulse.stale || pulse.error) ? <SummaryAge data={data} stale={pulse.stale} refreshing={pulse.refreshing} error={pulse.error} /> : null}
      {data ? <Overview data={data} />
        : failure ? <ErrorState message={failure} />
        : <LoadingState compact label="Combining ranked changes, assessment, positioning and the release calendar…" />}
      {data ? <CandidateSignalsMemo signals={data.tradingSignals ?? null} /> : null}
      {/* Let the summary finish before requesting the separate risk calculation. */}
      {pulse.refreshing ? null : <RiskPulseContext />}
      {data ? <>
        <div className="grid gap-4 xl:grid-cols-12">
          <WhatChanged data={data} className="xl:col-span-8" />
          <div className="min-w-0 space-y-4 xl:col-span-4">
            <CatalystsMemo catalysts={data.catalysts} horizon={data.horizon} className="" />
            <ReleasesMemo releases={data.releases ?? []} />
          </div>
        </div>
        <BullBearMemo evidence={data.evidence} />
      </> : null}
      <MovedPanels />
      <PluginSlot slot="dashboard.market-pulse" />
      {data ? <>
        <Panel
          sources={[
            'eia_weekly',
            'pricing',
            'cftc_cot',
            'options',
            'steo',
            'jodi'
          ]}
          title="Readings & why they differ"
          id="readings"
          aside="Same objects as /api/intelligence · nothing is merged into one label"
        >
          <div className="p-4"><ReadingsTable conclusions={data.conclusions ?? []} disagreements={data.disagreements ?? []} /></div>
        </Panel>
        <ImplicationsMemo implications={data.implications} horizon={data.horizon} />
        <QualityDetail data={data} />
      </> : null}
    </div>
  )
})

/** Placeholder for a panel whose data arrives with /api/market-pulse. No DataFreshness line: it also records a chart
 *  as read once it has been on screen, and nothing is charted yet. */
/** Active candidate rules from the Signal Monitor. Shown beside the readings, never counted in their votes. */
function CandidateSignals({ signals }: { signals: MarketPulseResponse['tradingSignals'] }) {
  if (!signals) return null
  const rows = [...signals.active.map(s => ({ ...s, pending: false })), ...signals.pending.map(s => ({ ...s, pending: true }))]
  return (
    <Panel
      sources={[
        'pricing',
        'eia_weekly',
        'cftc_cot'
      ]}
      title="Candidate signals"
      id="candidate-signals"
      aside={<Link
        className="text-accent-text"
        to={signals.link}
      >Signal Monitor →</Link>}
    >
      <div className="space-y-2 px-4 py-3 text-xs">
        <p className="text-muted">
          Evaluated {signals.evaluatedAt.slice(
            0,
            16
          ).replace(
            'T',
            ' '
          )} UTC{signals.stale ? <span className="text-amber"> · {signals.ageHours} h old</span> : null}
          {' · '}independent clusters: {([
            'bullish',
            'bearish',
            'risk'
          ] as const).map(k => `${k} ${signals.independent[k].independent}/${signals.independent[k].active}`).join(' · ')}
          {signals.unknown ? ` · ${signals.unknown} unknown (missing or stale data)` : ''}
        </p>
        {rows.length === 0 ? <p className="text-muted">No candidate rule is active for this horizon.</p> : (
          <ul className="space-y-1">{rows.map(s => (
            <li key={s.id} className="flex flex-wrap items-center gap-2">
              <Chip label={s.classification} tone={classTone(s.classification)} />
              <span className="text-foreground">{s.title}</span>
              {s.pending ? <span className="text-amber">awaiting confirmation{s.missing.length ? `: ${s.missing.join('; ')}` : ''}</span> : null}
              <span className="text-muted">
                {s.cadences.join('+')}
                {s.observed_through ? ` · data through ${s.observed_through}` : ''}
                {s.strength != null ? ` · strength ${Math.round(s.strength * 100)}%` : ''}
                {s.confidence ? ` · confidence ${s.confidence}` : ''}
              </span>
            </li>))}</ul>
        )}
        <p className="text-muted">{signals.disclaimer}</p>
      </div>
    </Panel>
  )
}

/** Shown while the page displays the last-known-good summary (or a failed refresh): when that summary was computed and
 *  how old it is, kept apart from the data dates of its sources and of the independent panels. */
function SummaryAge({ data, stale, refreshing, error }: { data: MarketPulseResponse; stale: boolean; refreshing: boolean; error: string | null }) {
  const now = useNow()
  const minutes = Math.max(0, Math.round((now - Date.parse(data.generatedAt)) / 60_000))
  const age = minutes < 90 ? `${minutes} min` : minutes < 48 * 60 ? `${Math.round(minutes / 60)} h` : `${Math.round(minutes / 1440)} d`
  const at = `${data.generatedAt.slice(0, 16).replace('T', ' ')} UTC`
  const failed = !!error
  return (
    <div
      role="status"
      className={`rounded-lg border px-3 py-2 text-xs leading-5 ${failed ? 'border-negative/50 bg-negative/10 text-foreground' : 'border-amber/40 bg-amber/10 text-foreground'}`}
    >
      <span className="font-semibold">{failed ? 'Fresh summary failed' : 'Last computed summary'}</span>
      {' · '}computed {at} ({age} ago).
      {failed ? <> Showing {stale ? 'the last successfully computed summary' : 'the summary above'}; the refresh error was: {error}</>
        : refreshing ? ' A fresh summary is being computed and will replace it.' : null}
      {' '}Readings, votes, evidence and the WTI quote below are as of that computation; source dates in "Data confidence" are
      what it saw. Panels with their own charts load current data independently and may be newer.
    </div>
  )
}

function WtiChip({ data }: { data: MarketPulseResponse }) {
  const wti = data.wti!
  const tone: Tone = wti.change == null ? 'neutral' : wti.change > 0 ? 'positive' : wti.change < 0 ? 'negative' : 'neutral'
  return (
    <Link
      to={wti.link}
      title={`${wti.source} · ${wti.basis}`}
      className="flex items-baseline gap-2 rounded-lg border border-edge bg-panel px-3 py-1.5 hover:border-line"
    >
      <span className="text-[10px] font-bold uppercase tracking-wider text-muted">WTI</span>
      <span className="font-mono text-sm font-semibold text-white">{wti.value.toFixed(2)}</span>
      {wti.change != null ? <span className={`font-mono text-[11px] ${TONE_TEXT[tone]}`}>{wti.change > 0 ? '+' : wti.change < 0 ? '−' : ''}{Math.abs(wti.change).toFixed(2)} {signedPercent(wti.pctChange) ? `(${signedPercent(wti.pctChange)})` : ''}</span> : null}
      <span className="text-[10px] text-muted">{formatDate(wti.date)} · {wti.basis.split(';')[0]}</span>
    </Link>
  )
}

// Overview -------------------------------------------------------------------------------------------------------
function Overview({ data }: { data: MarketPulseResponse }) {
  const qualityTone: Tone = data.quality.reading === 'good' ? 'positive' : data.quality.reading === 'degraded' ? 'warning' : 'negative'
  return (
    <section aria-label="Overview" className="grid grid-cols-1 items-start gap-2 sm:grid-cols-2 lg:grid-cols-4 2xl:grid-cols-7">
      {data.overview.map(factor => <FactorCard key={factor.key} factor={factor} primary={factor.key === 'physical'} />)}
      <div className="rounded-lg border border-edge bg-panel p-3">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-[10px] font-bold uppercase tracking-wider text-muted">Data confidence</h3>
          <Chip label={data.quality.reading} tone={qualityTone} />
        </div>
        <p className="mt-2 text-xs text-foreground">{data.quality.summary}</p>
        <ul className="mt-2 flex flex-wrap gap-1" aria-label="Source freshness">
          {data.quality.sources.map(source => <li key={source.id}>
            <Link
              to={source.link}
              title={`${source.label}: ${source.status}${source.latest ? ` · ${source.latest.slice(
                0,
                10
              )}` : ''}${source.detail ? ` · ${source.detail}` : ''}`}
              className={`block h-2 w-4 rounded-sm ${source.status === 'ok' ? 'bg-positive/70' : source.status === 'unavailable' ? 'bg-negative/80' : 'bg-amber/80'}`}
            >
              <span className="sr-only">{source.label}: {source.status}</span>
            </Link>
          </li>)}
        </ul>
        <p className="mt-2 text-[10px] text-muted">{data.assessment ? `Assessment ${data.assessment.asOf} · ${data.assessment.methodology}` : 'No saved assessment'} · <a
          href="#data-quality"
          className="text-accent-text hover:underline"
        >details</a></p>
      </div>
    </section>
  )
}

/** Collapsed: status, confidence, conclusion, signal counts and the first warning. Details: full summary, every
 *  warning and every evidence link. Nothing is computed here; all fields come from /api/market-pulse as before. */
function FactorCard({ factor, primary }: { factor: PulseFactor; primary: boolean }) {
  const tone = implicationTone(factor.reading)
  const { bullish, bearish, neutral } = factor.counts
  const [firstWarning, ...moreWarnings] = factor.warnings
  return (
    <div className={`flex min-w-0 flex-col rounded-lg border bg-panel px-3 py-2.5 ${primary ? 'border-line' : 'border-edge'}`}>
      <div className="flex items-center justify-between gap-2">
        <h3 className="min-w-0 text-[10px] font-bold uppercase leading-tight tracking-wider text-muted">{factor.label}</h3>
        <Chip label={factor.reading} tone={tone} />
      </div>
      <p className={`mt-1 text-[15px] font-semibold leading-snug ${TONE_TEXT[tone]}`}>{factor.state}</p>
      <p className="mt-0.5 flex flex-wrap gap-x-2 text-[11px] leading-4 text-muted">
        {factor.confidence ? <span className="text-subtle">{factor.confidence} confidence</span> : null}
        {bullish + bearish + neutral > 0 ? <span title="Signals in this horizon" className="whitespace-nowrap font-mono">
          <span className={TONE_TEXT.positive}>
            {bullish}
          </span> bull · <span className={TONE_TEXT.negative}>
            {bearish}
          </span> bear · {neutral} neutral</span> : null}
      </p>
      {firstWarning ? <p className="mt-1 line-clamp-1 text-[10px] leading-4 text-amber" title={firstWarning}>▲ {firstWarning}</p> : null}
      <details className="group pt-1.5 text-[11px] leading-4">
        <summary className="cursor-pointer list-none select-none text-[10px] font-semibold text-muted hover:text-subtle [&::-webkit-details-marker]:hidden">
          <span aria-hidden className="mr-1 inline-block transition-transform group-open:rotate-90">›</span>
          Details{moreWarnings.length ? <span className="font-normal text-amber"> · +{moreWarnings.length} warning{moreWarnings.length === 1 ? '' : 's'}</span> : null}
          <span className="font-normal"> · {factor.evidence.length} source{factor.evidence.length === 1 ? '' : 's'}</span>
        </summary>
        <div className="mt-1.5 space-y-1.5 border-t border-edge pt-1.5">
          <p className="text-subtle">{factor.summary}</p>
          {factor.warnings.length ? <ul className="space-y-0.5">
            {factor.warnings.map(w => <li
              key={w}
              className="text-[10px] text-amber"
            >▲ {w}</li>)}
          </ul> : null}
          {factor.evidence.length ? <ul className="space-y-0.5">
            {factor.evidence.map(r => <li key={r.id}>
              <Link
                to={r.link}
                className="text-accent-text hover:underline"
              >
                {r.label}
              </Link>
            </li>)}
          </ul> : null}
        </div>
      </details>
    </div>
  )
}

// What changed ---------------------------------------------------------------------------------------------------
function WhatChanged({ data, className }: { data: MarketPulseResponse; className: string }) {
  const stats = data.changeStats
  return (
    <Panel
      sources={['pricing', 'eia_weekly', 'cftc_cot', 'options', 'portwatch']}
      id="what-changed"
      title="What changed?"
      className={className}
      aside={<>Top {stats.shown} of {stats.candidates} ranked for this horizon · <Link
        to="/what-changed"
        className="text-accent-text hover:underline"
      >full feed</Link></>}
    >
      {data.changes.length ? <ol className="divide-y divide-edge">
        {data.changes.map((change, index) => <ChangeRow
          key={change.id}
          change={change}
          rank={index + 1}
        />)}
      </ol>
        : <p className="px-4 py-6 text-sm text-muted">No ranked change fits this horizon. {stats.outsideHorizon ? `${stats.outsideHorizon} change${stats.outsideHorizon === 1 ? '' : 's'} belong to other horizons.` : 'Check data confidence for missing sources.'}</p>}
      <p className="border-t border-edge px-4 py-2 text-[10px] text-muted">Ranked by tier, then rarity against each series' own history; at most three per group. Implications come from the
        market signals engine where it classifies the series; prices, notices and shipping are shown unclassified.</p>
    </Panel>
  )
}

function ChangeRow({ change, rank }: { change: PulseChange; rank: number }) {
  const [open, setOpen] = useState(false)
  const pct = signedPercent(change.pctChange)
  const tone = implicationTone(change.implication)
  return (
    <li>
      <div className="grid grid-cols-[1.25rem_minmax(0,1fr)_auto] items-start gap-x-3 gap-y-1 px-4 py-2.5 sm:grid-cols-[1.25rem_minmax(0,1.4fr)_minmax(0,1fr)_4.5rem]">
        <span className="col-start-1 row-start-1 pt-0.5 font-mono text-[11px] text-muted">{rank}</span>
        <div className="col-start-2 row-start-1 min-w-0">
          <div className="flex items-center gap-2">
            <span
              className={`h-1.5 w-1.5 shrink-0 rounded-full ${TIER_DOT[change.tier]}`}
              title={`${change.tier} significance`}
              aria-label={`${change.tier} significance`}
            />
            <Link to={change.link} className="truncate text-sm font-semibold text-foreground hover:text-accent-text">{change.title}</Link>
          </div>
          <p className="mt-0.5 truncate text-[11px] text-muted">{LAYER_LABEL[change.layer]} · {change.source} · {change.observationDate ? formatDate(change.observationDate) : '—'}{change.previousDate ? ` vs ${formatDate(change.previousDate)}` : ''}</p>
        </div>
        <div className="col-start-2 row-start-2 min-w-0 sm:col-start-3 sm:row-start-1">
          <p className="font-mono text-[13px] font-semibold text-white">
            {change.changeLabel}
            {pct ? <span className="ml-1.5 text-[11px] font-normal text-muted">
              {pct}
            </span> : null}
          </p>
          <p className="truncate font-mono text-[11px] text-muted">{change.previousLabel} → <span className="text-subtle">{change.currentLabel}</span></p>
        </div>
        <div className="col-start-3 row-start-1 row-span-2 flex flex-col items-end gap-1 sm:col-start-4 sm:row-span-1">
          <Chip
            label={change.implication === 'unclassified' ? 'n/c' : change.implication}
            tone={tone}
            title={change.implication === 'unclassified' ? 'Not classified: the engine gives no direction for this item' : `${change.implication}${change.implicationMarket ? ` for ${change.implicationMarket.replace(
              '_',
              ' '
            )}` : ''}`}
          />
          {change.stale ? <Chip label="stale" tone="warning" title={change.staleReason ?? ''} /> : null}
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen(!open)}
            className="text-[10px] font-semibold text-accent-text"
          >
            {open ? 'Hide' : 'Why'}
          </button>
        </div>
      </div>
      {open ? <ChangeDetail change={change} /> : null}
    </li>
  )
}

function ChangeDetail({ change }: { change: PulseChange }) {
  return (
    <div className="grid gap-3 bg-ink/40 px-4 py-3 text-[11px] leading-5 md:grid-cols-2">
      <div className="space-y-1.5">
        <p className="text-subtle"><span className="font-semibold text-foreground">Why it matters. </span>{change.whyItMatters}</p>
        {change.rationale ? <p className="text-muted"><span className="font-semibold text-subtle">Classification. </span>{change.rationale}</p> : null}
        {change.context.length ? <p className="text-muted">{change.context.join(' · ')}</p> : null}
        <p className="text-muted">
          {change.confidence ? `Confidence ${change.confidence} · ` : ''}
          {change.detectedAt ? `Detected ${change.detectedAt.slice(
            0,
            16
          ).replace(
            'T',
            ' '
          )} UTC` : ''}
        </p>
        {change.stale ? <p className="text-amber">{change.staleReason}</p> : null}
        <Link to={change.link} className="inline-block font-semibold text-accent-text hover:underline">Open source chart →</Link>
      </div>
      {change.seriesKey ? <SeriesHistory
        seriesKey={change.seriesKey}
        period={change.observationDate}
        title={change.title}
      /> : <p className="self-center text-muted">History lives on the source page; this item comes from the change feed, not a catalog series.</p>}
    </div>
  )
}

/** Inline drill-down: the series' stored history with the ranked observation marked. */
function SeriesHistory({ seriesKey, period, title }: { seriesKey: string; period: string | null; title: string }) {
  const result = useApi(signal => api.signalSeries(seriesKey, signal), [seriesKey])
  if (result.loading) return <p className="self-center text-muted">Loading history…</p>
  const points = (result.data?.history ?? []).filter(p => p.value != null)
  if (result.error || points.length < 2) return <p className="self-center text-muted">{result.error ?? 'Not enough stored history to chart.'}</p>
  const marked = points.find(p => p.period === period)
  return (
    <figure className="min-w-0">
      <figcaption className="mb-1 text-[10px] uppercase tracking-wider text-muted">{title} · last {points.length} observations</figcaption>
      <div className="h-36">
        <RowsChart
          rows={points}
          height={'100%'}
          x={{ kind: 'category', value: 'period', tick: value => String(value).slice(0, 7) }}
          formatAxis={{ left: value => compactNumber(Number(value)) }}
          domain={{ left: ['auto', 'auto'] }}
          legend={false}
          points={[
            ...(marked
              ? [
                  {
                    at: marked.period,
                    value: marked.value!,
                    radius: 5,
                    fill: '#4cc9f0',
                    stroke: 'rgb(var(--color-panel))',
                    width: 2,
                    label: '',
                  },
                ]
              : []),
          ]}
          series={[{ id: 'value', value: 'value', label: 'value', color: '#4cc9f0', width: 2, interpolation: 'monotone' }]}
          tooltip={(row, label, entries) => (
            <ChartRowTooltip
              row={row}
              label={label}
              entries={entries}
              format={value => [compactNumber(Number(value), 2), 'Value']}
            />
          )}
        />
      </div>
    </figure>
  )
}

// Catalysts ------------------------------------------------------------------------------------------------------
function Catalysts({ catalysts, horizon, className }: { catalysts: Catalyst[]; horizon: PulseHorizon; className: string }) {
  const now = useNow()
  return (
    <Panel
      sources={[
        'eia_weekly',
        'cftc_cot',
        'baker_hughes',
        'steo',
        'opec',
        'jodi'
      ]}
      id="catalysts"
      title="Upcoming catalysts"
      className={className}
      aside={horizon === 'long' ? 'All known' : horizon === 'short' ? 'Next 5 days' : 'Next 45 days'}
    >
      {catalysts.length ? <ul className="divide-y divide-edge">{catalysts.map(catalyst => {
        const when = catalystWhen(catalyst, now)
        return (
          <li key={catalyst.id} className="px-4 py-2.5">
            <div className="flex items-baseline justify-between gap-3">
              <Link to={catalyst.link} className="min-w-0 truncate text-[13px] font-semibold text-foreground hover:text-accent-text">{catalyst.title}</Link>
              <span className={`shrink-0 font-mono text-[11px] font-semibold ${TONE_TEXT[when.tone]}`}>{when.text}</span>
            </div>
            <div className="mt-0.5 flex items-baseline justify-between gap-3 text-[11px] text-muted">
              <span className="min-w-0 truncate" title={catalyst.updates}>{catalyst.updates}</span>
              <span className="shrink-0 font-mono">{catalystDate(catalyst)}</span>
            </div>
            <p
              className="mt-0.5 text-[10px] text-muted/80"
              title={catalyst.basisNote}
            ><span className="uppercase tracking-wide">
                {catalyst.basis}
              </span> · <span className="line-clamp-1 inline">
                {catalyst.basisNote}
              </span></p>
          </li>
        )
      })}</ul> : <p className="px-4 py-6 text-sm text-muted">No known release falls in this horizon.</p>}
      <p className="border-t border-edge px-4 py-2 text-[10px] text-muted">Scheduled = source calendar · rule = publisher's fixed release rule · estimated (≈) = median of stored release days, not an official date.</p>
    </Panel>
  )
}

// Confirmed releases (Events & Catalysts tracker) ------------------------------------------------------------------
function Releases({ releases }: { releases: MarketPulseResponse['releases'] }) {
  return (
    <Panel
      sources={[
        'eia_weekly',
        'cftc_cot',
        'baker_hughes',
        'steo',
        'opec'
      ]}
      id="releases"
      title="Confirmed releases"
      aside={<Link
        to="/catalysts"
        className="hover:text-accent-text"
      >All events →</Link>}
    >
      {releases.length ? <ul className="divide-y divide-edge">{releases.map(release => (
        <li key={release.id} className="px-4 py-2.5">
          <div className="flex items-baseline justify-between gap-3">
            <Link to={release.link} className="min-w-0 truncate text-[13px] font-semibold text-foreground hover:text-accent-text">{release.title}</Link>
            {release.significance ? <span className={`shrink-0 rounded border px-1 text-[10px] font-semibold ${release.significance === 'high' ? 'border-negative/60 text-negative' : 'border-amber/50 text-amber'}`}>
              {release.significance === 'high' ? '≥3σ' : '≥2σ'}
            </span> : null}
          </div>
          <p className="mt-0.5 text-[11px] text-subtle">{release.headline.join(' · ')}</p>
          {release.deviations.slice(
            0,
            3
          ).map(d => <p
            key={d.label}
            className="mt-0.5 text-[11px] text-amber"
          >
            {d.chart ? <Link
              to={d.chart}
              className="hover:underline"
            >
              {d.text}
            </Link> : d.text}
          </p>)}
          {release.picture.slice(0, 2).map(text => <p key={text} className="mt-0.5 text-[10px] text-muted">{text}</p>)}
          <p className="mt-0.5 text-[10px] text-muted">{release.referencePeriod}{release.at ? ` · ${release.at.slice(0, 10)}` : ''}</p>
        </li>
      ))}</ul> : <p className="px-4 py-6 text-sm text-muted">No notable release collected in this horizon.</p>}
      <p className="border-t border-edge px-4 py-2 text-[10px] text-muted">Published values captured at release. Deviations are ≥2σ against the metric's history or a hand-entered consensus; no move is attributed to them.</p>
    </Panel>
  )
}

// Bullish vs bearish ---------------------------------------------------------------------------------------------
function BullBear({ evidence }: { evidence: MarketPulseResponse['evidence'] }) {
  const tone = implicationTone(evidence.lean)
  return (
    <Panel
      sources={[
        'eia_weekly',
        'pricing',
        'cftc_cot',
        'options',
        'steo',
        'jodi'
      ]}
      id="bull-bear"
      title="Bullish vs bearish evidence"
      aside={<span className={TONE_TEXT[tone]}>
        {evidence.lean === 'mixed' ? 'Mixed — no conclusion drawn' : evidence.lean === 'unknown' ? 'Insufficient evidence' : `Leans ${evidence.lean}`}
      </span>}
    >
      <div className="grid gap-px bg-edge md:grid-cols-2">
        <EvidenceColumn title="Bullish" points={evidence.bullish} tone="positive" />
        <EvidenceColumn title="Bearish" points={evidence.bearish} tone="negative" />
      </div>
      {evidence.mixed.length ? <div className="border-t border-edge px-4 py-2.5">
        <h3 className="text-[10px] font-bold uppercase tracking-wider text-amber">Contradictory within one series</h3>
        <ul className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
          {evidence.mixed.map(p => <li
            key={p.id}
            className="text-[11px]"
          >
            <Link
              to={p.link}
              className="text-subtle hover:text-accent-text"
              title={p.detail}
            >
              {p.title}
            </Link>
          </li>)}
        </ul>
      </div> : null}
      <p className="border-t border-edge px-4 py-2 text-[10px] text-muted">{evidence.balance}</p>
    </Panel>
  )
}

function EvidenceColumn({ title, points, tone }: { title: string; points: EvidencePoint[]; tone: Tone }) {
  const layers = (['physical', 'market', 'financial'] as EvidenceLayer[]).map(layer => [layer, points.filter(p => p.layer === layer)] as const)
  return (
    <div className="min-w-0 bg-panel px-4 py-3">
      <h3 className={`text-[11px] font-bold uppercase tracking-wider ${TONE_TEXT[tone]}`}>{title} <span className="font-mono text-muted">
        {points.length}
      </span></h3>
      {points.length ? layers.map(([layer, rows]) => rows.length ? <div key={layer} className="mt-2">
        <p className="text-[10px] font-semibold uppercase tracking-wider text-muted">
          {LAYER_LABEL[layer]}
          {layer === 'financial' ? ' · positioning, not fundamentals' : ''}
        </p>
        <ul className="mt-1 space-y-1.5">{rows.map(p => <li key={p.id} className="min-w-0">
          <div className="flex items-center gap-2">
            {p.tier ? <span
              className={`h-1.5 w-1.5 shrink-0 rounded-full ${TIER_DOT[p.tier]}`}
              aria-label={`${p.tier} significance`}
            /> : <span
              className="h-1.5 w-1.5 shrink-0 rounded-full border border-muted"
              aria-label="assessment"
            />}
            <Link to={p.link} className="truncate text-[12px] font-semibold text-foreground hover:text-accent-text">{p.title}</Link>
            {p.date ? <span className="shrink-0 font-mono text-[10px] text-muted">{p.date.slice(0, 10)}</span> : null}
            {p.stale ? <Chip label="stale" tone="warning" /> : null}
          </div>
          <p className="line-clamp-2 pl-3.5 text-[11px] leading-4 text-muted" title={p.detail}>{p.detail}</p>
        </li>)}</ul>
      </div> : null) : <p className="mt-2 text-[11px] text-muted">No {title.toLowerCase()} evidence at medium or high significance.</p>}
    </div>
  )
}

// Trading implications -------------------------------------------------------------------------------------------
const KIND_STYLE: Record<Statement['kind'], { label: string; className: string }> = {
  observation: { label: 'Observed', className: 'border-line/40 text-subtle' },
  interpretation: { label: 'Interpretation', className: 'border-accent/40 text-accent-text' },
  scenario: { label: 'Scenario', className: 'border-amber/40 text-amber' }
}

function StatementLine({ statement }: { statement: Statement }) {
  const style = KIND_STYLE[statement.kind]
  return (
    <li className="flex gap-2 text-[11px] leading-5">
      <span className={`mt-0.5 h-fit shrink-0 rounded border px-1 text-[9px] font-bold uppercase tracking-wide ${style.className}`}>{style.label}</span>
      <span className="min-w-0 text-subtle">{statement.text} {statement.evidence.length && statement.kind !== 'observation' ? <Refs refs={statement.evidence.slice(
        0,
        3
      )} /> : null}</span>
    </li>
  )
}

function Implications({ implications, horizon }: { implications: HorizonImplication[]; horizon: PulseHorizon }) {
  return (
    <Panel
      sources={[
        'pricing',
        'options',
        'cftc_cot',
        'eia_weekly'
      ]}
      id="implications"
      title="Trading implications · WTI"
      aside="Conditions, not recommendations or price targets"
    >
      <div className="grid gap-px bg-edge lg:grid-cols-3">
        {implications.map(item => {
          const tone = implicationTone(item.lean)
          const selected = item.horizon === horizon
          return (
            <article
              key={item.horizon}
              className={`min-w-0 bg-panel px-4 py-3 ${selected ? 'ring-1 ring-inset ring-accent/40' : ''}`}
              aria-current={selected ? 'true' : undefined}
            >
              <header className="flex items-baseline justify-between gap-2">
                <h3 className="text-[11px] font-bold uppercase tracking-wider text-foreground">{item.label} <span className="font-normal normal-case tracking-normal text-muted">· {item.window}</span></h3>
                <Chip label={item.lean} tone={tone} title={`Weighted ${item.weights.bullish} bullish vs ${item.weights.bearish} bearish`} />
              </header>
              <ul className="mt-2 space-y-1">{item.statements.map((s, i) => <StatementLine key={i} statement={s} />)}</ul>
              {item.confirms.length ? <>
                <h4 className="mt-3 text-[10px] font-semibold uppercase tracking-wider text-positive/90">
                  {item.lean === 'bullish' || item.lean === 'bearish' ? 'Confirms if' : 'Bullish case needs'}
                </h4>
                <ul className="mt-1 space-y-1">{item.confirms.map((s, i) => <StatementLine key={i} statement={s} />)}</ul>
              </> : null}
              {item.invalidates.length ? <>
                <h4 className="mt-3 text-[10px] font-semibold uppercase tracking-wider text-negative/90">
                  {item.lean === 'bullish' || item.lean === 'bearish' ? 'Invalidated if' : 'Bearish case needs'}
                </h4>
                <ul className="mt-1 space-y-1">{item.invalidates.map((s, i) => <StatementLine key={i} statement={s} />)}</ul>
              </> : null}
              {item.gaps.length ? <p className="mt-3 text-[10px] text-amber">{item.gaps.join(' ')}</p> : null}
            </article>
          )
        })}
      </div>
    </Panel>
  )
}

// Data quality detail --------------------------------------------------------------------------------------------
function QualityDetail({ data }: { data: MarketPulseResponse }) {
  return (
    <details id="data-quality" className="rounded-xl border border-edge bg-panel px-4 py-3 text-[11px] text-muted">
      <summary className="cursor-pointer text-xs font-semibold text-subtle">Data freshness, gaps and method <span className="font-normal text-muted">· {data.quality.summary}</span></summary>
      <div className="mt-3 grid gap-4 lg:grid-cols-2">
        <ul className="space-y-1">{data.quality.sources.map(source => <li key={source.id} className="flex items-baseline gap-2">
          <span
            className={`h-1.5 w-1.5 shrink-0 rounded-full ${source.status === 'ok' ? 'bg-positive' : source.status === 'unavailable' ? 'bg-negative' : 'bg-amber'}`}
            aria-hidden="true"
          />
          <Link to={source.link} className="font-semibold text-foreground hover:text-accent-text">{source.label}</Link>
          <span>{source.status}{source.latest ? ` · ${source.latest.slice(0, 16).replace('T', ' ')}` : ''}</span>
        </li>)}</ul>
        <div className="space-y-2">
          {data.quality.gaps.length ? <ul className="space-y-1">
            {data.quality.gaps.map(gap => <li
              key={gap}
              className="text-amber"
            >▲ {gap}</li>)}
          </ul> : <p>No known gaps.</p>}
          <p>Physical fundamentals show the saved assessment's own overall reading (a direction needs two of supply, demand and
            inventories agreeing and none opposing; editorial thresholds). Horizon votes weight fresh evidence by tier
            (high 3, medium 2); a lean needs at least twice the opposing weight (unvalidated weights). Financial
            positioning and volatility never vote on fundamentals. Generated {data.generatedAt.slice(
            0,
            16
          ).replace(
            'T',
            ' '
          )} UTC.</p>
        </div>
      </div>
    </details>
  )
}

// The summary renders twice when a last-known-good one is shown first; with useMarketPulse reusing unchanged parts of
// the fresh summary, these sections skip the second render when their own data did not change.
const CandidateSignalsMemo = memo(CandidateSignals)
const CatalystsMemo = memo(Catalysts)
const ReleasesMemo = memo(Releases)
const BullBearMemo = memo(BullBear)
const ImplicationsMemo = memo(Implications)

/** Where the detailed panels went (summary variant): one link per moved panel, grouped by subject page. */
function MovedPanels() {
  const groups = new Map<string, { label: string; area: string; links: Array<{ to: string; title: string }> }>()
  for (const id of PULSE_MOVED) {
    const placement = panelPlacement(id)
    if (!placement) continue
    const path = subjectPath(placement.area, placement.entry)
    const group = groups.get(path) ?? { label: placement.entry.label, area: placement.area.label, links: [] }
    group.links.push({ to: `${path}#${placement.block.id}`, title: placement.block.title })
    groups.set(path, group)
  }
  return (
    <Panel title="Detailed charts" id="detailed-charts" aside="Each chart now sits with its subject">
      <ul className="grid gap-3 p-4 sm:grid-cols-2 xl:grid-cols-4">
        {[...groups].map(([path, group]) => (
          <li key={path} className="min-w-0">
            <Link to={path} className="text-xs font-semibold text-foreground hover:text-accent-text">{group.label}</Link>
            <span className="ml-1.5 text-[10px] text-muted">{group.area}</span>
            <ul className="mt-1 space-y-0.5">
              {group.links.map((link) => <li key={link.to}>
                <Link
                  to={link.to}
                  className="text-[11px] text-accent-text hover:underline"
                >
                  {link.title}
                </Link>
              </li>)}
            </ul>
          </li>
        ))}
        <li>
          <Link to={positioningLink()} className="text-[11px] text-accent-text hover:underline">Speculative Oil Positioning</Link>
        </li>
      </ul>
    </Panel>
  )
}
