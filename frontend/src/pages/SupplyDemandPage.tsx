import { AsOfDate } from '../components/AsOfDate'
import { useReplaceSearchParams } from '../hooks/useReplaceSearchParams'
import { BlocksTable } from '../sections/supply-demand/BlocksTable'
import { Chip } from '../components/Chip'
import { Panel } from '../components/ResearchPanel'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import { asOfFromSearch } from '../lib/inventoryIntel'
import { RelatedReadings } from '../components/ReadingsPanel'
import { TONE_TEXT } from '../lib/marketPulse'
import { countryFromSearch, DIRECTION_LABEL, directionTone, formatKbd, formatMbd, INCREASE, STATE_LABEL } from '../lib/supplyDemand'
import { ErrorState, LoadingState } from '../components/LoadingState'
import type { SdSignal, SourceStatus, SupplyDemandOverview, WorldSummary } from '../../shared/types/supplyDemand'
import { SouthAmericaCrudeSection } from '../components/SouthAmericaCrudeExports'
import { SouthAmericaProductionExportsPanel } from '../components/SouthAmericaProductionExports'

import { BalancePanel, WaterfallPanel } from '../sections/supply-demand/BalancePanels'
import { ContributionsPanel, CountryPanel } from '../sections/supply-demand/CountryPanels'
import { AgreementPanel, OpecPanel } from '../sections/supply-demand/SourcePanels'
import { pct, signed, Stat } from '../sections/supply-demand/presentation'

// Provider estimates are shown side by side with their original coverage and units.
// Headline ------------------------------------------------------------------------------------------------------------
function ReadingPanel({ data }: { data: SupplyDemandOverview }) {
  const r = data.reading
  const b = data.balance
  return (
    <Panel className="scroll-mt-4"
      sources={[
        'steo',
        'opec',
        'eia_international',
        'jodi'
      ]}
      title="Global fundamentals"
      aside={`EIA STEO ${data.release.vintage} · released ${formatDate(data.release.released)}`}
    >
      <div className="grid gap-4 p-4 lg:grid-cols-[300px_1fr]">
        <div>
          <p className={`text-2xl font-bold ${TONE_TEXT[directionTone(r.direction)]}`}>{DIRECTION_LABEL[r.direction]}</p>
          <p className="mt-0.5 text-xs text-subtle">{STATE_LABEL[r.state]}</p>
          {b.available ? (
            <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-2">
              <Stat
                label={`Balance ${b.last3[0]}–${b.last3[2]}`}
                value={`${signed(b.avg3)} ±${formatKbd(
                  b.uncertainty_avg3,
                  false,
                  false
                )}`}
                note="3-month average supply minus demand; ± is the typical revision"
              />
              <Stat label="Prior 3 months" value={signed(b.prior_avg3)} />
              <Stat label="Change" value={signed(b.change)} note={b.rule} />
              <Stat
                label="Reported OECD stocks"
                value={b.oecd_avg3 != null ? `${signed(b.oecd_avg3)} (${b.oecd_agreement === 'same_direction' ? 'same direction' : 'opposite'})` : '—'}
              />
            </dl>
          ) : <p className="mt-2 text-xs text-muted">{b.reason}</p>}
        </div>
        <div className="space-y-3">
          <p className="text-sm leading-6 text-foreground">{r.text}</p>
          <SourceChips sources={data.sources} />
          <p className="rounded border border-amber/30 bg-amber/5 p-2 text-[11px] leading-4 text-amber/90">{data.caveat}</p>
          <p className="text-[10px] leading-4 text-muted"><span className="font-semibold uppercase tracking-wider text-amber">Editorial thresholds</span> · direction (getting tighter or looser vs the prior 3 months) and state (deficit or surplus) answer different questions and can legitimately differ.</p>
          {data.warnings.length ? <ul className="space-y-1 text-[11px] text-amber/90">{data.warnings.map((w, i) => <li key={i}>⚠ {w}</li>)}</ul> : null}
        </div>
      </div>
    </Panel>
  )
}

function SourceChips({ sources }: { sources: SourceStatus[] }) {
  return (
    <ul className="flex flex-wrap gap-1.5">
      {sources.map(s => (
        <li key={s.id} className="flex items-center gap-1.5 rounded border border-edge/70 px-2 py-1 text-[11px]" title={s.detail ?? undefined}>
          <span aria-hidden className={`h-1.5 w-1.5 rounded-full ${s.status === 'ok' ? 'bg-positive' : s.status === 'stale' ? 'bg-amber' : 'bg-negative'}`} />
          {s.link ? <Link
            to={s.link}
            className="font-semibold text-foreground hover:underline"
          >
            {s.label}
          </Link> : <span className="font-semibold text-foreground">
            {s.label}
          </span>}
          <span className="text-muted">
            {s.status === 'unavailable' ? 'unavailable' : `${s.observation ?? s.latest ?? ''}${s.status === 'stale' ? ' · stale' : ''}`}
          </span>
        </li>
      ))}
    </ul>
  )
}

function SignalsPanel({ signals, onCountry }: { signals: SdSignal[]; onCountry: (iso2: string) => void }) {
  const [all, setAll] = useState(false)
  const shown = all ? signals : signals.slice(0, 8)
  return (
    <Panel className="scroll-mt-4" sources={['steo', 'opec', 'eia_international', 'jodi']} title="Significant changes, ranked" aside="score = size (vs 500 kb/d) × historical rarity">
      <ol className="divide-y divide-edge/50">
        {shown.map(s => (
          <li key={s.id} className="flex flex-wrap items-start gap-x-3 gap-y-1 px-4 py-2">
            <span className="w-8 shrink-0 text-right font-mono text-[11px] text-muted" title="Score">{s.score?.toFixed(0) ?? '—'}</span>
            <Chip label={s.tier} tone={s.tier === 'high' ? 'warning' : 'neutral'} />
            <Chip label={s.effect} tone={directionTone(s.effect)} title="Effect on the global balance" />
            <div className="min-w-0 flex-1">
              <p className="text-xs font-semibold text-white">
                {s.kind === 'country' ? <button
                  type="button"
                  className="text-left hover:underline"
                  onClick={() => onCountry(s.id.slice(8))}
                >
                  {s.title}
                </button> : s.title}
              </p>
              <p className="text-[11px] leading-4 text-muted">{s.detail} · {s.source}</p>
            </div>
          </li>
        ))}
      </ol>
      {signals.length > 8 ? <button
        type="button"
        onClick={() => setAll(!all)}
        className="px-4 pb-3 text-[11px] font-semibold text-accent-text hover:underline"
      >
        {all ? 'Show fewer' : `Show all ${signals.length}`}
      </button> : null}
    </Panel>
  )
}

// World supply and demand ------------------------------------------------------------------------------------------
function RangeBar({ w }: { w: WorldSummary }) {
  const r = w.range
  if (r.minimum == null || r.maximum == null || r.maximum <= r.minimum) return null
  const pos = Math.max(0, Math.min(100, (w.value - r.minimum) / (r.maximum - r.minimum) * 100))
  return (
    <div>
      <div
        className="relative mt-1 h-2 rounded-full bg-edge/60"
        role="img"
        aria-label={`Latest value at ${pct(r.percentile)} of the ${r.years}-year range`}
      >
        <span
          className="absolute top-1/2 h-3 w-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-panel"
          style={{
            left: `${pos}%`,
            background: INCREASE
          }}
        />
      </div>
      <div className="mt-1 flex justify-between text-[10px] text-muted">
        <span>{formatMbd(r.minimum)}</span><span>{r.years}-year range · {pct(r.percentile)}</span><span>{formatMbd(r.maximum)}</span>
      </div>
    </div>
  )
}

function WorldCard({ title, w, id }: { title: string; w: WorldSummary | { available: false; reason: string | null }; id: string }) {
  if (!w.available) return <div id={id} className="rounded-lg border border-dashed border-edge p-3 text-xs text-muted">{title}: {w.reason}</div>
  return (
    <article id={id} className="flex min-w-0 scroll-mt-4 flex-col gap-2 rounded-lg border border-edge bg-ink/40 p-3">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-white">
            {title}
          </h3>
          <p className="text-[10px] text-muted">{w.label} · {w.source} · petroleum and other liquids</p>
        </div>
        {w.recent_estimate ? <Chip
          label="EIA estimate"
          tone="warning"
          title={`${w.period} is reported ${w.lag_months} month(s) before release; recent months are revised`}
        /> : null}
      </div>
      <div className="flex flex-wrap items-baseline gap-x-3">
        <span className="text-xl font-bold text-white">{formatMbd(w.value)}</span>
        <span className="text-sm font-semibold text-foreground">{signed(w.mom)} m/m</span>
        <span className="text-sm text-subtle">{signed(w.yoy)} y/y{w.yoy_pct != null ? ` (${w.yoy_pct > 0 ? '+' : ''}${w.yoy_pct.toFixed(1)}%)` : ''}</span>
      </div>
      <p className="text-[11px] text-muted">{formatDate(`${w.period}-01`, true)} vs {formatDate(`${w.previous.period}-01`, true)}</p>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1.5">
        <Stat label="m/m significance" value={pct(w.mom_percentile)} note={`Size of this move against ${w.range.years} years of monthly moves`} />
        <Stat label="y/y significance" value={pct(w.yoy_percentile)} />
        <Stat label={`Seasonal norm (${w.period.slice(5)} m/m)`} value={signed(w.seasonal.norm)} note={w.seasonal.basis} />
        <Stat label="vs seasonal norm" value={signed(w.seasonal.deviation)} note={w.seasonal.basis} />
      </dl>
      <RangeBar w={w} />
      <p className="text-[10px] leading-4 text-muted">History from {w.history.releases} archived releases ({w.history.oldest}–{w.history.newest}). {w.history.note}</p>
    </article>
  )
}

export function SupplyDemandPage() {
  const [params, update] = useReplaceSearchParams()
  const asOf = asOfFromSearch(params.get('as_of'))
  const country = countryFromSearch(params.get('country'))
  const overview = useApi(signal => api.supplyDemandOverview(asOf, signal), [asOf])
  const openCountry = (iso2: string) => {
    update(
      'country',
      iso2
    )
    setTimeout(
      () => document.getElementById('country')?.scrollIntoView({
        behavior: 'smooth',
        block: 'start'
      }),
      50
    )
  }

  const header = (
    <div className="mb-4 flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
      <div className="min-w-0">
        <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-muted">Global Supply &amp; Demand</p>
        <h1 className="text-page mt-1 font-semibold text-foreground">Are global oil fundamentals tightening or loosening?</h1>
        <p className="mt-1 max-w-3xl text-xs leading-5 text-muted">The world balance comes from one EIA STEO release, so supply, demand and their components share definitions and
          vintage. EIA International, OPEC and JODI are compared alongside it, never added into it. Recent months are estimates with revision uncertainty shown.</p>
      </div>
      <AsOfDate value={asOf} onChange={value => update('as_of', value)} title="Point-in-time view: only reports released by the end of this date">
        {asOf ? <button type="button" onClick={() => update('as_of', null)} className="ml-2 font-semibold text-accent-text hover:underline">Latest</button> : null}
      </AsOfDate>
    </div>
  )
  if (overview.loading && !overview.data) return <div>{header}<LoadingState label="Computing global supply and demand…" /></div>
  if (overview.error || !overview.data) return <div>{header}<ErrorState message={overview.error || 'No supply-demand data returned'} /></div>
  const data = overview.data
  return (
    <div className="space-y-4">
      {header}
      {data.point_in_time ? <p
        role="status"
        className="rounded-lg border border-amber/30 bg-amber/5 px-3 py-2 text-xs text-amber"
      >Point-in-time view as of {formatDate(data.as_of.slice(
        0,
        10
      ))}: STEO {data.release.vintage} and reports released by then.</p> : null}
      <ReadingPanel data={data} />
      {data.point_in_time ? null : <RelatedReadings topics={['physical', 'supply', 'demand']} highlight="supply_demand" />}
      <SignalsPanel signals={data.signals} onCountry={openCountry} />
      <div className="grid gap-3 lg:grid-cols-2">
        <WorldCard title="World supply" w={data.supply.world} id="supply" />
        <WorldCard title="World demand" w={data.demand.world} id="demand" />
      </div>
      <div className="grid gap-4 xl:grid-cols-2">
        <Panel className="scroll-mt-4"
          sources={['steo']}
          title="Supply by region and bloc"
        >
          <div className="p-4">
            <BlocksTable
              rows={data.supply.regions}
              caption="OPEC and non-OPEC regions add up to world supply"
            />
          </div>
        </Panel>
        <Panel className="scroll-mt-4"
          sources={['steo']}
          title="Demand by bloc and region"
        >
          <div className="p-4">
            <BlocksTable
              rows={data.demand.blocs}
              caption="OECD + non-OECD = world; regions are a second, separate split"
            />
          </div>
        </Panel>
      </div>
      <BalancePanel b={data.balance} />
      <WaterfallPanel waterfalls={data.waterfalls} />
      <ContributionsPanel data={data} onCountry={openCountry} />
      {country ? <CountryPanel iso2={country} asOf={asOf} onClose={() => update('country', null)} /> : null}
      <OpecPanel opec={data.opec} />
      <AgreementPanel a={data.agreement} />
      {data.point_in_time ? null : <SouthAmericaCrudeSection />}
      {data.point_in_time ? null : <SouthAmericaProductionExportsPanel />}
      <p className="text-[10px] text-muted">Computed {formatDate(data.generated_at.slice(
        0,
        10
      ))} from stored releases. <Link
        to="/eia/global-balance"
        className="text-accent-text hover:underline"
      >STEO balance &amp; forecasts</Link> · <Link
        to="/opec"
        className="text-accent-text hover:underline"
      >OPEC targets</Link> · <Link
        to="/data-sources"
        className="text-accent-text hover:underline"
      >Data sources</Link></p>
    </div>
  )
}
