import { weeklyCot } from '../../shared/lib/cotChanges.ts'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { seriesMetadata, jodiDefinitions, type SeriesDefinition } from '../../shared/config/seriesMetadata'
import type { JodiResponse, SeriesMeta, TimePoint } from '../../shared/types/data'
import type { ChangeCategory, ChangeItem, ChangeSourceStatus, ChangeWindow, DimensionSummary, Significance, WhatChangedResponse } from '../../shared/types/whatChanged'
import { currentStats } from '../../shared/lib/stats'
import { changeUnit, formatDate, formatValue, ordinalPercentile } from '../../shared/lib/format'
import { describeSeries } from '../lib/signals'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { Freshness } from '../components/Freshness'
import { MovementBadge, LabelBadge } from '../components/SignalBadge'
import { DataFreshness } from '../components/DataFreshness'
import { changeDetails, changeWithUnit } from '../lib/whatChangedRows'

// Homepage: "What changed in the oil market since the previous relevant observation?" The ranking and every
// statistic come from /api/what-changed (server/research/whatChanged.ts); this page only filters and lays out the feed.

const CATEGORY_LABELS: Record<ChangeCategory, string> = {
  price: 'Price', curve: 'Curve', products: 'Products', inventories: 'Inventories', supply: 'Supply', demand: 'Demand',
  positioning: 'Positioning', options: 'Options', volatility: 'Volatility', physical: 'Physical', notices: 'Notices', assessment: 'Assessment'
}
const TIER_STYLE: Record<Significance, { label: string; bar: string; text: string; chip: string }> = {
  high: { label: 'High', bar: 'bg-negative', text: 'text-negative', chip: 'border-negative/40 bg-negative/10 text-negative' },
  medium: { label: 'Medium', bar: 'bg-amber', text: 'text-amber', chip: 'border-amber/40 bg-amber/10 text-amber' },
  low: { label: 'Low', bar: 'bg-line', text: 'text-subtle', chip: 'border-line/40 bg-line/10 text-subtle' }
}
const WINDOWS: Array<{ value: ChangeWindow; label: string; title: string }> = [
  { value: 'latest', label: 'Since previous snapshot', title: 'Each source\'s latest observation vs its previous observation, however old' },
  { value: 'today', label: 'Today', title: 'Only observations that became available today (UTC)' }
]

function timeLabel(value: string | null) {
  if (!value) return '—'
  if (!value.includes('T')) return formatDate(value)
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : `${formatDate(value.slice(0, 10))} ${date.toISOString().slice(11, 16)} UTC`
}

export function OverviewPage() {
  const [changeWindow, setWindow] = useState<ChangeWindow>('latest')
  const [showLow, setShowLow] = useState(false)
  const [selectedCategory, setCategory] = useState<ChangeCategory | 'all'>('all')
  const feed = useApi(signal => api.whatChanged(changeWindow, signal), [changeWindow])

  const header = (
    <PageHeader
      sources={[
        'pricing',
        'eia_weekly',
        'cftc_cot',
        'options',
        'portwatch',
        'nga',
        'official_notices'
      ]}
      title="What changed in the oil market"
      subtitle="Significant changes since each source's previous relevant observation, ranked by how unusual they are against their own history (z-score, change percentile, explicit severity) — never by raw size across units. There is no combined bullish/bearish score."
      actions={<div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="Comparison window" className="inline-flex rounded-lg border border-edge bg-panel p-0.5">
          {WINDOWS.map(option => <button
            key={option.value}
            type="button"
            title={option.title}
            aria-pressed={changeWindow === option.value}
            onClick={() => setWindow(option.value)}
            className={`rounded-md px-3 py-1.5 text-xs font-semibold transition ${changeWindow === option.value ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}
          >
            {option.label}
          </button>)}
        </div>
        <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-edge bg-panel px-3 py-1.5 text-xs text-subtle">
          <input type="checkbox" checked={showLow} onChange={event => setShowLow(event.target.checked)} /> Show low
        </label>
        {feed.loading && feed.data ? <span role="status" className="text-xs text-muted">Updating…</span> : null}
      </div>}
    />
  )
  if (feed.loading && !feed.data) return <div>
    {header}
    <LoadingState label="Collecting changes across prices, curve, products, fundamentals, positioning, options and physical data…" />
  </div>
  if (feed.error || !feed.data) return <div>{header}<ErrorState message={feed.error || 'No change feed returned'} /></div>
  const data = feed.data
  const categories = [...new Set(data.items.map(item => item.category))]
  // A category picked in another window may have no items here: fall back to all instead of an unrecoverable empty view.
  const category = selectedCategory !== 'all' && categories.includes(selectedCategory) ? selectedCategory : 'all'
  const visible = data.items.filter(item => (showLow || item.significance !== 'low') && (category === 'all' || item.category === category))
  const hiddenLow = data.items.filter(item => item.significance === 'low' && (category === 'all' || item.category === category)).length

  return (
    <div className="space-y-5">
      {header}
      <SourceStrip sources={data.sources} />
      {categories.length > 1 ? <div className="flex flex-wrap gap-1.5" role="group" aria-label="Category filter">
        {(['all', ...categories] as const).map(value => <button
          key={value}
          type="button"
          aria-pressed={category === value}
          onClick={() => setCategory(value)}
          className={`rounded-full border px-3 py-1 text-[11px] font-semibold ${category === value ? 'border-accent/50 bg-accent/10 text-accent-text' : 'border-edge text-muted hover:text-foreground'}`}
        >
          {value === 'all' ? `All (${data.items.length})` : `${CATEGORY_LABELS[value]} (${data.items.filter(item => item.category === value).length})`}
        </button>)}
      </div> : null}
      {visible.length ? (['high', 'medium', 'low'] as const).map(tier => {
        const rows = visible.filter(item => item.significance === tier)
        return rows.length ? <TierSection key={tier} tier={tier} items={rows} /> : null
      }) : <NoChanges data={data} hiddenLow={showLow ? 0 : hiddenLow} onShowLow={() => setShowLow(true)} onLatest={() => setWindow('latest')} />}
      {visible.length && !showLow && hiddenLow ? <p className="text-xs text-muted">{hiddenLow} low-significance change{hiddenLow === 1 ? '' : 's'} hidden · <button
        type="button"
        className="text-accent-text underline"
        onClick={() => setShowLow(true)}
      >show</button></p> : null}
      <Dimensions dimensions={data.dimensions} assessment={data.assessment} />
      <Methodology data={data} />
      <KeySeries />
    </div>
  )
}

function SourceStrip({ sources }: { sources: ChangeSourceStatus[] }) {
  const tone = { ok: 'bg-positive', stale: 'bg-amber', partial: 'bg-amber', unavailable: 'bg-negative' }
  return (
    <section aria-label="Data freshness" className="flex flex-wrap gap-2">
      {sources.map(source => <Link
        key={source.id}
        to={source.link}
        title={[source.status, source.detail].filter(Boolean).join(' · ')}
        className={`inline-flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-[11px] ${source.status === 'ok' ? 'border-edge text-muted' : 'border-amber/30 bg-amber/5 text-amber'} hover:border-line`}
      >
        <span className={`h-1.5 w-1.5 rounded-full ${tone[source.status]}`} aria-hidden="true" />
        <span className="font-semibold text-foreground">{source.label}</span>
        <span>{source.status === 'ok' ? timeLabel(source.latest) : `${source.status}${source.latest ? ` · ${timeLabel(source.latest)}` : ''}`}</span>
      </Link>)}
    </section>
  )
}

function TierSection({ tier, items }: { tier: Significance; items: ChangeItem[] }) {
  const style = TIER_STYLE[tier]
  return (
    <section aria-label={`${style.label} significance`} className="rounded-xl border border-edge bg-panel shadow-panel">
      <h2 className={`flex items-center gap-2 border-b border-edge px-4 py-2.5 text-xs font-bold uppercase tracking-[0.18em] ${style.text}`}>
        <span className={`h-2 w-2 rounded-full ${style.bar}`} aria-hidden="true" />{style.label}<span className="font-mono text-muted">{items.length}</span>
      </h2>
      <ul className="divide-y divide-edge">{items.map(item => <ChangeRow key={item.id} item={item} />)}</ul>
    </section>
  )
}

const MONO_DETAILS = new Set(['Change', 'Comparison', 'Observation dates', 'Became known'])

function ChangeRow({ item }: { item: ChangeItem }) {
  const [open, setOpen] = useState(false)
  const tier = item.significance ? TIER_STYLE[item.significance] : null
  const panelId = `change-${item.id.replace(/[^A-Za-z0-9_-]/g, '-')}`
  // Significance reads from weight and the existing tier accent, not extra badges: High rows are bold with a solid
  // accent, Medium rows lighter with a faint one, Low rows muted with none.
  // (The accent is its own element: the list's divider colour would override a border-left colour on the <li>.)
  const emphasis = item.significance === 'high' ? 'font-semibold text-foreground' : item.significance === 'medium' ? 'font-medium text-foreground' : 'text-muted'
  const accent = item.significance === 'high' ? 'bg-negative/70' : item.significance === 'medium' ? 'bg-amber/40' : ''
  return (
    <li className={`relative ${emphasis}`}>
      {accent ? <span aria-hidden="true" className={`absolute inset-y-0 left-0 w-0.5 ${accent}`} /> : null}
      <div className="flex items-stretch">
        <button
          type="button"
          aria-expanded={open}
          aria-controls={panelId}
          onClick={() => setOpen(value => !value)}
          className="grid min-w-0 flex-1 grid-cols-[auto_minmax(0,1fr)] items-baseline gap-x-2 gap-y-0.5 px-3 py-2 text-left hover:bg-line/5 sm:grid-cols-[auto_minmax(0,1fr)_minmax(0,auto)_6.5rem]"
        >
          <span aria-hidden="true" className={`inline-block w-3 text-[10px] text-muted transition-transform ${open ? 'rotate-90' : ''}`}>▶</span>
          <span className="min-w-0">
            <span className="block truncate text-sm">{item.title}</span>
            <span className="mt-0.5 block text-[11px] font-normal text-muted">
              <span className="font-semibold uppercase tracking-wide text-muted">{CATEGORY_LABELS[item.category]}</span>
              {tier ? <> · <span className={tier.text}>{tier.label}</span></> : null}
              {item.stale ? <> · <span className="text-amber">Stale</span></> : null}
            </span>
          </span>
          <span className={`col-start-2 font-mono text-sm ${item.significance === 'low' ? 'text-subtle' : 'text-white'} sm:col-start-auto sm:text-right`}>
            {changeWithUnit(
              item.changeLabel,
              item.unit
            )}
          </span>
          <span
            className="col-start-2 font-mono text-[11px] font-normal text-muted sm:col-start-auto sm:text-right"
            title="Observation date"
          >
            {timeLabel(item.currentDate)}
          </span>
        </button>
        <Link to={item.link} aria-label={`Open ${item.title}`} title="Open the source page"
          className="flex shrink-0 items-center px-3 text-sm font-normal text-muted hover:text-accent-text">↗</Link>
      </div>
      <div id={panelId} hidden={!open} className="space-y-2 border-t border-edge/60 bg-line/5 px-4 py-3 pl-8 text-[11px] font-normal">
        <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[9rem_minmax(0,1fr)]">
          {changeDetails(item, timeLabel).map(detail => <div key={detail.label} className="contents">
            <dt className="text-muted">{detail.label}</dt>
            <dd className={`${MONO_DETAILS.has(detail.label) ? 'font-mono' : ''} ${detail.label === 'Stale' ? 'text-amber' : 'text-subtle'}`}>
              {detail.value}
            </dd>
          </div>)}
        </dl>
        <p className="leading-5 text-muted">{item.explanation}</p>
        <Link to={item.link} className="inline-block text-accent-text underline">Open {item.title} →</Link>
      </div>
    </li>
  )
}

function NoChanges({ data, hiddenLow, onShowLow, onLatest }: { data: WhatChangedResponse; hiddenLow: number; onShowLow: () => void; onLatest: () => void }) {
  const notOk = data.sources.filter(source => source.status !== 'ok')
  return (
    <section className="rounded-xl border border-dashed border-edge bg-panel/60 p-6 text-sm">
      <h2 className="font-semibold text-foreground">No meaningful changes{data.window === 'today' ? ` today (${formatDate(data.today)}, UTC)` : ''}</h2>
      <p className="mt-2 max-w-3xl text-muted">
        {data.window === 'today'
          ? 'No source published or observed anything new today that reached the significance thresholds.'
          : 'Every source\'s latest change is within its normal historical range.'}
        {data.suppressed ? ` ${data.suppressed} smaller change${data.suppressed === 1 ? ' was' : 's were'} below the Low threshold (score < ${data.thresholds.low}) or had no usable statistic.` : ''}
        {notOk.length ? ` Check data freshness: ${notOk.map(source => `${source.label} (${source.status})`).join(', ')}.` : ''}
      </p>
      <div className="mt-3 flex gap-3 text-xs">
        {hiddenLow ? <button
          type="button"
          className="text-accent-text underline"
          onClick={onShowLow}
        >Show {hiddenLow} low-significance change{hiddenLow === 1 ? '' : 's'}</button> : null}
        {data.window === 'today' ? <button
          type="button"
          className="text-accent-text underline"
          onClick={onLatest}
        >Compare with each source's previous snapshot</button> : null}
      </div>
    </section>
  )
}

function Dimensions({ dimensions, assessment }: { dimensions: DimensionSummary[]; assessment: WhatChangedResponse['assessment'] }) {
  const tone = (direction: string | null) => direction === 'bullish' ? 'positive' : direction === 'bearish' ? 'negative' : 'neutral'
  return (
    <section aria-label="Assessment dimensions">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold text-foreground">Assessment dimensions</h2>
        <DataFreshness sources={[
          'eia_weekly',
          'pricing',
          'cftc_cot',
          'steo',
          'jodi',
          'opec'
        ]} />
        <p className="text-[11px] text-muted">{assessment ? <>Saved assessment {assessment.asOf} · {assessment.methodology} · <Link
          to="/oil-market"
          className="text-accent-text underline"
        >details</Link></> : 'No saved assessment'} · each dimension stands alone; nothing is combined into one score</p>
      </div>
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
        {dimensions.map(d => <Link key={d.name} to={d.link} className="rounded-lg border border-edge bg-panel p-3 transition hover:border-line">
          <div className="flex items-start justify-between gap-2">
            <h3 className="text-xs font-bold uppercase tracking-wide text-foreground">{d.title}</h3>
            {d.changes ? <span
              className="rounded bg-accent/10 px-1.5 font-mono text-[10px] text-accent-text"
              title="Significant changes in this feed"
            >
              {d.changes}
            </span> : null}
          </div>
          {d.available ? <>
            <div className="mt-2 flex flex-wrap gap-1">
              <LabelBadge label={d.regime && d.direction === 'not_directional' ? d.regime : d.direction ?? '—'} tone={tone(d.direction)} />
              {d.confidence ? <LabelBadge label={`${d.confidence} conf.`} /> : null}
            </div>
            <p
              className="mt-2 line-clamp-3 text-[11px] leading-4 text-muted"
              title={d.basis ?? ''}
            >
              {d.regime && d.direction !== 'not_directional' ? `${d.regime}. ` : ''}
              {d.basis ?? d.state}
            </p>
            {d.freshness && d.freshness !== 'fresh' ? <p className="mt-1 text-[10px] text-amber">Evidence {d.freshness}</p> : null}
          </> : <p className="mt-2 text-[11px] text-muted">Not in the saved assessment{assessment?.methodology ? ` (${assessment.methodology})` : ''}; prepared from the next sync.</p>}
        </Link>)}
      </div>
    </section>
  )
}

function Methodology({ data }: { data: WhatChangedResponse }) {
  return (
    <details className="rounded-lg border border-edge bg-panel px-4 py-3 text-xs leading-5 text-muted">
      <summary className="cursor-pointer font-semibold text-subtle">How changes are ranked</summary>
      <p className="mt-2">Every item gets a 0–100 score: the share of its own reference history that was less extreme. Weekly fundamentals use
        the change standardized against same-season changes of the prior five years (z → score via the normal
        distribution); COT uses trailing three-year weekly changes; prices, cracks and spreads use the percentile of
        the daily move against five years of history (spot proxies where listed-contract history is short). PortWatch
        anomalies use PortWatch's own 7-day vs one-year z-scores and are limited to oil chokepoints and major crude
        exporters at |z| ≥ 1.5. Notices and regime changes use their explicit severity. Where history is too short,
        saved assessment thresholds apply and are labelled “Rule”.</p>
      <p className="mt-2">High ≥ {data.thresholds.high} (≈ |z| ≥ 2), Medium ≥ {data.thresholds.medium} (≈ |z| ≥ 1.3), Low ≥ {data.thresholds.low}; anything below is suppressed as noise ({data.suppressed} in this view). Level percentiles are shown as context and never rank an item. Stale observations stay visible but never rank above Low. Generated {timeLabel(data.generatedAt)}.</p>
    </details>
  )
}

// Latest key series (the previous overview), loaded only when opened ------------------------------------------
type OverviewItem = {
  id: string
  label: string
  route: string
  meta: SeriesMeta
  points: TimePoint[]
  definition: SeriesDefinition
  coverageWarning?: string
  /** Release freshness follows the newest reported period even when it is not shown. */
  freshnessDate?: string
}

function jodiItem(id: string, label: string, route: string, response: JodiResponse, definition: SeriesDefinition): OverviewItem {
  // Only months passing the coverage gate are displayed: a partially reported month
  // sums fewer countries and would understate the global total.
  const latestRaw = response.points.at(-1)
  const coverageWarning = latestRaw && !latestRaw.complete
    ? `Latest month ${latestRaw.period} incomplete (${latestRaw.coverageRatio == null ? 'n/a' : Math.round(latestRaw.coverageRatio * 100)}% of reporting countries, ${latestRaw.volumeCoverageRatio == null ? 'n/a' : (latestRaw.volumeCoverageRatio * 100).toFixed(1)}% of usual volume); showing last complete month`
    : undefined
  return { id, label, route, meta: response.meta, definition, coverageWarning, freshnessDate: latestRaw?.date,
    points: response.points.map((point) => ({ ...point, value: point.gatedValue })) }
}

const cotDefinition = (id: string, label: string): SeriesDefinition => ({
  id,
  name: label,
  shortName: label,
  source: 'CFTC/ICE Disaggregated COT',
  sourceCode: 'managed_money_net',
  unit: 'contracts',
  frequency: 'weekly',
  description: 'Managed money net futures contracts.',
  whyItMatters: 'Shows speculative positioning flow and crowding.',
  bullishWhen: 'Net contracts increase.',
  bearishWhen: 'Net contracts decrease.',
  bullishDirection: 'higher',
  caveats: 'Crowded positioning and flow direction are distinct.',
  defaultTransform: 'level',
  supportsSeasonality: false
})

const rigDefinition: SeriesDefinition = {
  id: 'oil-rigs',
  name: 'U.S. Oil Rigs',
  shortName: 'Oil rigs',
  source: 'Baker Hughes',
  sourceCode: 'oil_rigs',
  unit: 'rigs',
  frequency: 'weekly',
  description: 'Active U.S. oil rigs.',
  whyItMatters: 'Medium-term supply-capacity context.',
  bullishWhen: 'Rig activity contracts.',
  bearishWhen: 'Rig activity expands.',
  bullishDirection: 'lower',
  caveats: 'Not an immediate production measure.',
  defaultTransform: 'level',
  supportsSeasonality: false
}

function KeySeries() {
  const [open, setOpen] = useState(false)
  return (
    <details className="rounded-lg border border-edge bg-panel/60 px-4 py-3" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer text-sm font-semibold text-foreground">Latest key series <span className="font-normal text-muted">— levels, percentiles and z-scores of individual series</span></summary>
      {open ? <KeySeriesGrid /> : null}
    </details>
  )
}

function KeySeriesGrid() {
  const loaded = useApi(async (signal) => {
    const [
      crude, cushing, gasoline, distillate, production, inputs, gasolineDemand,
      wtiCot, brentCot, rigs, jodiProduction, jodiDemand
    ] = await Promise.all([
      api.eia('us_commercial_crude_stocks_weekly', signal), api.eia('cushing_crude_stocks_weekly', signal),
      api.eia('us_gasoline_stocks_weekly', signal), api.eia('us_distillate_stocks_weekly', signal),
      api.eia('us_crude_production_weekly', signal), api.eia('us_refiner_crude_inputs_weekly', signal),
      api.eia('us_gasoline_product_supplied_weekly', signal), api.cot('wti', signal), api.cot('brent', signal),
      api.rigs(signal), api.jodi('production', undefined, signal), api.jodi('demand', undefined, signal)
    ])
    const eiaRows: Array<[string, string, string, typeof crude]> = [
      ['crude', 'EIA Crude Stocks', '/eia/crude-stocks', crude], ['cushing', 'Cushing Stocks', '/eia/cushing', cushing],
      ['gasoline', 'Gasoline Stocks', '/eia/gasoline', gasoline], ['distillate', 'Distillate Stocks', '/eia/distillates', distillate],
      ['production', 'U.S. Crude Production', '/eia/production', production], ['inputs', 'Refinery Inputs', '/eia/refinery-inputs', inputs],
      ['gasoline-demand', 'Gasoline Demand Proxy', '/eia/gasoline-demand', gasolineDemand]
    ]
    const items: OverviewItem[] = eiaRows.map(([, label, route, response]) => ({
      id: response.meta.id,
      label,
      route,
      meta: response.meta,
      points: response.points,
      definition: seriesMetadata[response.meta.id]
    }))
    items.push(
      {
        id: 'wti-cot',
        label: 'Managed Money · WTI',
        route: '/cot/wti/managed-money',
        meta: wtiCot.meta,
        points: weeklyCot(wtiCot.points, false, true).map((point) => ({
          ...point,
          value: point.managedNet
        })),
        definition: cotDefinition(
          'wti-cot',
          'Managed Money WTI'
        )
      },
      {
        id: 'brent-cot',
        label: 'Managed Money · Brent',
        route: '/cot/brent/managed-money',
        meta: brentCot.meta,
        points: brentCot.points.map((point) => ({
          ...point,
          value: point.managedNet
        })),
        definition: cotDefinition(
          'brent-cot',
          'Managed Money Brent'
        )
      },
      {
        id: 'oil-rigs',
        label: 'U.S. Oil Rigs',
        route: '/rigs/oil',
        meta: rigs.meta,
        points: rigs.points.map((point) => ({
          ...point,
          value: point.oil
        })),
        definition: rigDefinition
      },
      jodiItem('jodi-production', 'JODI Global Production', '/jodi/production', jodiProduction, jodiDefinitions.production),
      jodiItem('jodi-demand', 'JODI Global Demand', '/jodi/demand', jodiDemand, jodiDefinitions.demand)
    )
    return items
  })

  if (loaded.loading) return <div className="mt-3"><LoadingState label="Loading latest key series…" /></div>
  if (loaded.error || !loaded.data) return <div className="mt-3"><ErrorState message={loaded.error || 'No overview data returned'} /></div>
  return (
    <div className="mt-3 space-y-3">
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
        {loaded.data.map((item) => <SignalCard key={item.id} item={item} />)}
      </div>
      <p className="text-xs leading-5 text-muted">Percentiles answer “what percentage of historical observations were below the current value?” Badges show only the
        latest movement; bullish/bearish market-state labels come from the Oil Market assessment. COT crowding and
        JODI coverage require the dedicated report pages.</p>
    </div>
  )
}

function SignalCard({ item }: { item: OverviewItem }) {
  const raw = currentStats(item.points)
  const stats = raw && item.id.endsWith('-cot') && item.points.at(-1)?.managedNetChange === null
    ? { ...raw, change: null, percentChange: null } : raw
  if (!stats) return (
    <Link
      to={item.route}
      className="rounded-xl border border-edge bg-panel p-4"
    >
      <h2 className="text-sm font-semibold">
        {item.label}
      </h2>
      <p className="mt-5 text-xs text-muted">No data</p>
    </Link>
  )
  const signal = describeSeries(item.points, item.definition)
  return (
    <Link to={item.route} className="group rounded-xl border border-edge bg-panel p-4 shadow-panel transition hover:-translate-y-0.5 hover:border-line">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-[10px] font-bold uppercase tracking-wider text-muted">
            {item.meta.sourceShort || item.definition.source}
          </p>
          <h2 className="mt-1 text-sm font-semibold text-foreground group-hover:text-white">
            {item.label}
          </h2>
        </div>
        <MovementBadge description={signal} />
      </div>
      <div className="mt-5 flex items-end justify-between gap-4">
        <p className="font-mono text-xl font-semibold text-white">
          {formatValue(
            stats.value,
            item.definition.unit
          )}
        </p>
        <p className={`font-mono text-xs ${stats.change == null ? 'text-muted' : 'text-subtle'}`}>
          {formatValue(
            stats.change,
            changeUnit(item.definition.unit),
            true
          )}
        </p>
      </div>
      <div className="mt-4 grid grid-cols-3 gap-2 border-t border-edge pt-3 text-[10px]">
        <div>
          <span className="block uppercase text-muted">Change</span>
          <strong className="mt-0.5 block font-mono text-subtle">
            {stats.percentChange == null ? '—' : `${stats.percentChange >= 0 ? '+' : ''}${stats.percentChange.toFixed(2)}%`}
          </strong>
        </div>
        <div>
          <span className="block uppercase text-muted">5Y %ile</span>
          <strong className="mt-0.5 block text-subtle">
            {ordinalPercentile(stats.percentile5y).replace(
              ' percentile',
              ''
            )}
          </strong>
        </div>
        <div>
          <span className="block uppercase text-muted">z-score</span>
          <strong className="mt-0.5 block font-mono text-subtle">
            {stats.zscore == null ? '—' : stats.zscore.toFixed(2)}
          </strong>
        </div>
      </div>
      <div className="mt-3"><Freshness meta={item.meta} observationDate={item.freshnessDate ?? stats.date} /></div>
      {item.coverageWarning ? <div className="mt-3"><LabelBadge label={item.coverageWarning} tone="warning" /></div> : null}
      <p className="mt-3 truncate text-[10px] text-muted">Observation {formatDate(stats.date, item.meta.frequency === 'monthly')} · {item.meta.sourceCode}</p>
    </Link>
  )
}
