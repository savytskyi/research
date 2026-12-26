import { STOCK_CURRENT } from '../lib/researchChartStyle'
import { AsOfDate } from '../components/AsOfDate'
import { useReplaceSearchParams } from '../hooks/useReplaceSearchParams'
import { SeasonalPanel, WindowPicker } from '../sections/inventory/SeasonalInventory'
import { Chip } from '../components/Chip'
import { Panel } from '../components/ResearchPanel'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import { TONE_TEXT } from '../lib/marketPulse'
import { asOfFromSearch, directionTone, formatMb, formatStock, ordinal, OUTCOME_LABEL, SEVERITY_DOT, signedZ, windowFromSearch } from '../lib/inventoryIntel'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { RelatedReadings } from '../components/ReadingsPanel'
import type { AvailableMetric, CrudeBalance, FlowSummary, InterpretationNote, InventoryMetric, InventoryOverview, SurpriseTable, Tightness } from '../../shared/types/inventoryIntel'
import { DataFreshness } from '../components/DataFreshness'
import { ApiWeeklyPanel } from '../components/ApiWeeklyPanel'
import { EuCrudeInventories } from '../components/EuCrudeInventories'
import { EuCrudeBreakdownPanel } from '../components/EuCrudeBreakdown'
import { RegionalCrudeInventories } from '../components/RegionalCrudeInventories'
import { GlobalStockChange } from '../components/GlobalStockChange'

// Inventory Intelligence. Every number, label and reading comes from /api/inventory-intel;
// this page only lays it out. Commercial, strategic and OECD stocks stay in separate sections and are never summed.

// Validated against the dark panel surface (dataviz validator): current year blue, previous year amber (dashed).
function SourceLinks({ m }: { m: Pick<AvailableMetric, 'link' | 'source_url' | 'series_key'> }) {
  const catalogId = m.series_key.startsWith('catalog:') ? m.series_key.slice(8) : null
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
      {m.link ? <Link to={m.link} className="text-accent-text hover:underline">Chart page</Link> : null}
      {catalogId ? <a
        href={`/api/energy/series/${catalogId}`}
        target="_blank"
        rel="noreferrer"
        className="text-accent-text hover:underline"
      >Stored observations</a> : null}
      {catalogId ? <a
        href={`/api/market-signals/series?key=${encodeURIComponent(m.series_key)}&history=52`}
        target="_blank"
        rel="noreferrer"
        className="text-accent-text hover:underline"
      >Signal history</a> : null}
      {m.source_url ? <a href={m.source_url} target="_blank" rel="noreferrer" className="text-accent-text hover:underline">Source ↗</a> : null}
    </div>
  )
}

function RangeBar({ m }: { m: AvailableMetric }) {
  if (!m.range5.available) return <p className="text-[11px] text-muted">5-year range: {m.range5.reason}</p>
  const r = m.range5
  const pos = r.position == null ? null : Math.max(0, Math.min(100, r.position))
  const avg = m.seasonal_level.available && r.maximum > r.minimum ? (m.seasonal_level.average - r.minimum) / (r.maximum - r.minimum) * 100 : null
  return (
    <div>
      <div className="relative mt-1 h-2 rounded-full bg-edge/60" role="img"
        aria-label={`Latest value at ${pos?.toFixed(0) ?? '—'}% of the ${r.years}-year same-week range`}>
        {avg != null && avg >= 0 && avg <= 100 ? <span
          className="absolute top-[-2px] h-3 w-px bg-subtle/70"
          style={{ left: `${avg}%` }}
          title="Seasonal average"
        /> : null}
        {pos != null ? <span
          className="absolute top-1/2 h-3 w-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-panel"
          style={{
            left: `${pos}%`,
            background: STOCK_CURRENT
          }}
        /> : null}
      </div>
      <div className="mt-1 flex justify-between text-[10px] text-muted">
        <span>{formatStock(r.minimum, m.unit)}</span>
        <span>{r.below_range ? 'below range' : r.above_range ? 'above range' : `${r.years}y same-week range`}</span>
        <span>{formatStock(r.maximum, m.unit)}</span>
      </div>
    </div>
  )
}

function Stat({ label, value, note }: { label: string; value: React.ReactNode; note?: string }) {
  return <div><dt className="text-[10px] uppercase tracking-wider text-muted">{label}</dt><dd className="text-xs text-foreground" title={note}>{value}</dd></div>
}

function MetricCard({ metric, onChart }: { metric: InventoryMetric; onChart: (id: string) => void }) {
  if (!metric.available) {
    return <div className="rounded-lg border border-dashed border-edge p-3">
      <p className="text-sm font-semibold text-white">
        {metric.label}
      </p>
      <p className="mt-1 text-xs text-muted">
        {metric.reason ?? 'Unavailable'}
      </p>
    </div>
  }
  const m = metric
  const c = m.classification
  const monthly = m.frequency === 'monthly'
  const fresh = m.freshness.status
  const lv = m.seasonal_level
  return (
    <article className="flex min-w-0 flex-col gap-2 rounded-lg border border-edge bg-ink/40 p-3">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold text-white">{m.label}</h3>
          <p className="text-[10px] leading-4 text-muted">{m.scope}</p>
        </div>
        <Chip
          label={fresh === 'current' ? 'current' : fresh === 'awaiting_release' ? 'release due' : fresh}
          tone={fresh === 'stale' ? 'warning' : fresh === 'current' ? 'neutral' : 'muted'}
          title={m.freshness.rule}
        />
      </div>
      <div className="flex flex-wrap items-baseline gap-x-3">
        <span className="text-xl font-bold text-white">{formatStock(m.latest.value, m.unit)}</span>
        <span className={`text-sm font-semibold ${m.change == null ? 'text-muted' : 'text-foreground'}`}>{formatStock(
          m.change,
          m.unit,
          true
        )} {monthly ? 'm/m' : 'w/w'}</span>
        {c.unusual ? <Chip
          label={`unusual ${m.group === 'cover' ? (c.change === 'draw' ? 'fall' : 'rise') : c.change}`}
          tone="warning"
          title={`Same-season z ${signedZ(c.change_z)}`}
        /> : null}
      </div>
      <p className="text-[11px] text-muted">{monthly ? 'Month' : 'Week ending'} {formatDate(
        m.latest.period,
        monthly
      )}{m.latest.released_at ? ` · released ${formatDate(m.latest.released_at.slice(
        0,
        10
      ))}` : ''}</p>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1.5">
        <Stat
          label="Previous"
          value={m.previous ? `${formatStock(
            m.previous.value,
            m.unit
          )} (${formatDate(
            m.previous.period,
            monthly
          )})` : m.previous_reason ?? '—'}
        />
        <Stat label={`${m.window}y seasonal avg`} value={lv.available ? formatStock(lv.average, m.unit) : '—'} note={lv.available ? undefined : lv.reason} />
        <Stat
          label="vs seasonal norm"
          value={lv.available ? `${formatStock(
            lv.deviation,
            m.unit,
            true
          )}${lv.deviation_pct != null ? ` (${lv.deviation_pct > 0 ? '+' : ''}${lv.deviation_pct.toFixed(1)}%)` : ''}` : '—'}
        />
        <Stat
          label="Seasonal percentile"
          value={m.percentile.available ? ordinal(m.percentile.percentile) : '—'}
          note={m.percentile.available ? m.percentile.basis : m.percentile.reason}
        />
        <Stat
          label={`Change vs norm`}
          value={m.seasonal_change.norm != null ? `${formatStock(
            m.seasonal_change.norm,
            m.unit,
            true
          )} norm · ${signedZ(m.seasonal_change.z)}` : '—'}
          note={m.seasonal_change.norm_reason ?? m.seasonal_change.z_reason}
        />
        <Stat
          label={`${m.trend.periods ?? (monthly ? 3 : 4)}-${monthly ? 'month' : 'week'} trend`}
          value={`${c.trend} ${formatStock(
            m.trend.change,
            m.unit,
            true
          )} · ${signedZ(m.trend.z)}`}
          note="Change over the trend window vs the same-season change in prior years"
        />
      </dl>
      <RangeBar m={m} />
      <div className="mt-auto flex flex-wrap items-center justify-between gap-2 border-t border-edge/60 pt-2">
        <SourceLinks m={m} />
        <button type="button" onClick={() => onChart(m.id)} className="text-[11px] font-semibold text-accent-text hover:underline">Seasonal chart ↓</button>
      </div>
    </article>
  )
}

function TightnessPanel({ t }: { t: Tightness }) {
  const tone = directionTone(t.outcome)
  return (
    <Panel
      sources={[
        'eia_weekly',
        'jodi',
        'steo'
      ]}
      title="Inventory tightness"
      aside={`${t.weights.tightening} tightening : ${t.weights.loosening} loosening (weighted)`}
    >
      <div className="grid gap-4 p-4 lg:grid-cols-[260px_1fr]">
        <div>
          <p className={`text-2xl font-bold ${TONE_TEXT[tone]}`}>{OUTCOME_LABEL[t.outcome]}</p>
          <p className="mt-1 text-xs text-subtle">{t.explanation}</p>
          <p className="mt-2 text-[11px] text-muted">{t.counts.tightening} tightening · {t.counts.loosening} loosening · {t.counts.neutral} neutral · {t.counts.unknown} unknown</p>
          <p className="mt-3 rounded border border-amber/30 bg-amber/5 p-2 text-[11px] leading-4 text-amber/90">{t.caveat}</p>
          <p className="mt-2 text-[10px] leading-4 text-muted">{t.rule}</p>
          <p className="mt-1 text-[10px] font-semibold uppercase tracking-wider text-amber">Editorial weights and thresholds · not validated against prices</p>
        </div>
        <ul className="grid gap-1.5 sm:grid-cols-2">
          {t.signals.map(s => (
            <li key={s.id} className="flex items-start gap-2 rounded border border-edge/70 px-2 py-1.5">
              <Chip label={s.direction} tone={directionTone(s.direction)} />
              <div className="min-w-0">
                <p className="text-[11px] font-semibold text-foreground">{s.link ? <Link
                  to={s.link}
                  className="hover:underline"
                >
                  {s.label}
                </Link> : s.label} <span className="font-normal text-muted">· weight {s.weight}</span></p>
                <p className="text-[11px] leading-4 text-muted">{s.explanation}</p>
              </div>
            </li>
          ))}
        </ul>
      </div>
    </Panel>
  )
}

function SurprisePanel({ tables }: { tables: SurpriseTable[] }) {
  const [selected, setSelected] = useState(tables[0]?.metric ?? '')
  const table = tables.find(t => t.metric === selected) ?? tables[0]
  if (!table) return null
  return (
    <Panel
      sources={['eia_weekly']}
      title="EIA WPSR surprises"
      aside={table.consensus_recorded ? `${table.consensus_recorded} releases with recorded consensus` : 'No consensus recorded — model baseline shown, labelled'}
    >
      <div className="space-y-2 p-4">
        <div role="group" aria-label="WPSR metric" className="inline-flex flex-wrap rounded-lg border border-edge p-0.5">
          {tables.map(t => <button
            key={t.metric}
            type="button"
            aria-pressed={t.metric === table.metric}
            onClick={() => setSelected(t.metric)}
            className={`rounded-md px-2.5 py-1 text-[11px] font-semibold ${t.metric === table.metric ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}
          >
            {t.label.replace(
              /^US /,
              ''
            )}
          </button>)}
        </div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] text-left text-[11px]">
            <thead className="text-muted">
              <tr>
                {[
                  'Week ending',
                  'Released',
                  'Actual Δ',
                  'Consensus',
                  'Surprise',
                  'Prev. week Δ',
                  'Δ vs prev. week',
                  'Model baseline*',
                  'vs model',
                  'z'
                ].map(h => <th
                  key={h}
                  className="px-2 py-1 font-semibold"
                >
                  {h}
                </th>)}
              </tr>
            </thead>
            <tbody>{[...table.rows].reverse().map(r => (
              <tr key={r.period} className="border-t border-edge/50 text-subtle">
                <td className="px-2 py-1">{formatDate(r.period)}</td>
                <td className="px-2 py-1 text-muted">{r.released_at ? formatDate(r.released_at.slice(0, 10)) : '—'}</td>
                <td
                  className="px-2 py-1 font-semibold text-white"
                  title={r.revised_since_release ? `First released as ${formatMb(r.first_release)}` : undefined}
                >
                  {formatMb(r.actual)}
                  {r.revised_since_release ? ' (rev.)' : ''}
                </td>
                <td
                  className="px-2 py-1"
                  title={r.consensus?.source ?? r.consensus_reason ?? undefined}
                >
                  {r.consensus ? `${formatMb(r.consensus.value)}${r.consensus.quality === 'backfilled' ? ' (backfilled)' : ''}` : <span className="text-muted">none recorded</span>}
                </td>
                <td className="px-2 py-1">{r.consensus ? formatMb(r.consensus.surprise) : '—'}</td>
                <td className="px-2 py-1">{formatMb(r.previous_change)}</td>
                <td className="px-2 py-1">{formatMb(r.change_vs_previous)}</td>
                <td className="px-2 py-1 text-muted">{formatMb(r.model.value)}</td>
                <td className="px-2 py-1">{formatMb(r.model.deviation)}</td>
                <td className="px-2 py-1">{signedZ(r.model.z)}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
        <p className="text-[10px] leading-4 text-muted">Million barrels. Consensus appears only when it was recorded in the events database, with its source and quality; it is never derived from history. *{table.rows.at(-1)?.model.label}</p>
      </div>
    </Panel>
  )
}

function NotesPanel({ notes, metrics }: { notes: InterpretationNote[]; metrics: InventoryMetric[] }) {
  const cushing = metrics.find(m => m.id === 'cushing')
  return (
    <Panel sources={['eia_weekly', 'jodi', 'steo']} title="Interpretation">
      <div className="space-y-3 p-4">
        {notes.length ? <ul className="space-y-2">{notes.map((n, i) => (
          <li key={i} className="flex gap-2 text-xs leading-5 text-subtle">
            <span className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${SEVERITY_DOT[n.severity]}`} aria-label={`${n.severity} importance`} />
            <span><span className="mr-1 text-[10px] font-bold uppercase tracking-wide text-muted">{n.kind.replace(/_/g, ' ')}</span>{n.text}</span>
          </li>))}</ul> : <p className="text-xs text-muted">No unusual moves or conflicts this period.</p>}
        {cushing ? <p className="rounded border border-edge/70 p-2 text-[11px] leading-4 text-muted">
          <span className="font-semibold text-foreground">Why Cushing matters for WTI. </span>
          {cushing.why}
        </p> : null}
      </div>
    </Panel>
  )
}

function FlowsPanel({ flows, balance }: { flows: FlowSummary[]; balance: CrudeBalance }) {
  return (
    <Panel sources={['eia_weekly']} title="Cross-metric context (US weekly)">
      <div className="space-y-4 p-4">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] text-left text-[11px]">
            <thead className="text-muted">
              <tr>
                {[
                  'Metric',
                  'Week',
                  'Latest',
                  'Δ w/w',
                  '4-wk avg',
                  'vs seasonal 4-wk',
                  'Seasonal %ile',
                  'Effect on stocks'
                ].map(h => <th
                  key={h}
                  className="px-2 py-1 font-semibold"
                >
                  {h}
                </th>)}
              </tr>
            </thead>
            <tbody>{flows.map(f => (
              <tr key={f.id} className="border-t border-edge/50 text-subtle">
                <td className="px-2 py-1 font-semibold text-foreground">
                  {f.link ? <Link
                    to={f.link}
                    className="hover:underline"
                  >
                    {f.label}
                  </Link> : f.label}
                  {f.source_url ? <a
                    href={f.source_url}
                    target="_blank"
                    rel="noreferrer"
                    className="ml-1 text-accent-text"
                  >↗</a> : null}
                </td>
                {f.available ? <>
                  <td className="px-2 py-1 text-muted">{f.period ? formatDate(f.period) : '—'}</td>
                  <td className="px-2 py-1">{formatStock(f.value, f.unit ?? '')}</td>
                  <td className="px-2 py-1">{formatStock(f.change, f.unit ?? '', true)}</td>
                  <td className="px-2 py-1">{formatStock(f.avg4, f.unit ?? '')}</td>
                  <td className="px-2 py-1">{formatStock(f.avg4_vs_season, f.unit ?? '', true)}</td>
                  <td className="px-2 py-1">{ordinal(f.percentile)}</td>
                </> : <td colSpan={6} className="px-2 py-1 text-muted">{f.reason}</td>}
                <td className="px-2 py-1 text-muted">{f.effect}</td>
              </tr>))}</tbody>
          </table>
        </div>
        {balance.available ? (
          <div>
            <h3 className="text-[11px] font-bold uppercase tracking-wider text-subtle">Crude balance check · week ending {formatDate(balance.latest.period)}</h3>
            <div className="mt-2 grid grid-cols-2 gap-3 sm:grid-cols-5">
              <Stat label="Δ total crude incl. SPR" value={formatStock(balance.latest.actual, 'kb', true)} />
              <Stat label="Implied by flows" value={formatStock(balance.latest.implied, 'kb', true)} />
              <Stat
                label="Residual"
                value={`${formatStock(
                  balance.latest.residual,
                  'kb',
                  true
                )} · ${signedZ(balance.residual_z)}`}
                note="z vs the prior 52 weeks' residuals"
              />
              <Stat label="of which commercial" value={formatStock(balance.latest.commercial_change, 'kb', true)} />
              <Stat label="of which SPR" value={formatStock(balance.latest.spr_change, 'kb', true)} />
            </div>
            <p className="mt-2 text-[10px] leading-4 text-muted">{balance.formula}. {balance.note}</p>
          </div>
        ) : <p className="text-xs text-muted">Crude balance check unavailable: {balance.reason}</p>}
      </div>
    </Panel>
  )
}

function Section({ title, note, children, sources }: { title: string; note?: string; children: React.ReactNode; sources?: string[] }) {
  return (
    <div>
      <div className="mb-2 flex flex-wrap items-baseline gap-2">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">
          {title}
        </h2>
        {note ? <span className="text-[11px] text-muted">
          {note}
        </span> : null}
        {sources?.length ? <DataFreshness
          sources={sources}
          className="basis-full"
        /> : null}
      </div>
      {children}
    </div>
  )
}

export function InventoryIntelPage() {
  const [params, update] = useReplaceSearchParams()
  const window = windowFromSearch(params.get('window'))
  const asOf = asOfFromSearch(params.get('as_of'))
  const provenance = params.get('provenance') === 'reconstructed' ? 'reconstructed' : 'strict'
  const [metric, setMetric] = useState('crude')
  const overview = useApi(signal => api.inventoryOverview(window, asOf, provenance, signal), [window, asOf, provenance])
  const setWindow = (w: number) => update('window', w === 5 ? null : String(w))
  const showChart = (id: string) => {
    setMetric(id)
    document.getElementById('seasonal')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  const header = (
    <div className="mb-4 flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
      <div className="min-w-0">
        <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-muted">Inventory Intelligence · WTI</p>
        <h1 className="text-page mt-1 font-semibold text-foreground">Are inventories tightening or loosening?</h1>
        <p className="mt-1 max-w-3xl text-xs leading-5 text-muted">Stored EIA weekly and STEO observations against their own same-season history. Commercial, strategic and OECD stocks
          are separate scopes and are never added together. Inventory evidence is one input to the oil balance, not a price forecast.</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <WindowPicker window={window} setWindow={setWindow} />
        <AsOfDate value={asOf} onChange={value => update('as_of', value)} title="Point-in-time view: only observations released by the end of this date" />
        {asOf ? <label className="flex items-center gap-1 text-[11px] text-muted">
          <input type="checkbox" checked={provenance === 'reconstructed'} onChange={e => update('provenance', e.target.checked ? 'reconstructed' : null)} />
          Include reconstructed history
        </label> : null}
        {asOf ? <button
          type="button"
          onClick={() => update(
            'as_of',
            null
          )}
          className="text-[11px] font-semibold text-accent-text hover:underline"
        >Latest</button> : null}
      </div>
    </div>
  )
  // The weekly API and Global Stocks panels can load independently of the overview.
  const globalStocks = <GlobalStockChange key="global-stock-change" asOf={asOf} />
  if (overview.loading && !overview.data) return <div className="space-y-4">
    {header}
    <ApiWeeklyPanel />
    <LoadingState label="Computing seasonal inventory statistics…" />
    {globalStocks}
  </div>
  if (overview.error || !overview.data) return <div className="space-y-4">
    {header}
    <ApiWeeklyPanel />
    <ErrorState message={overview.error || 'No inventory data returned'} />
    {globalStocks}
  </div>
  const data: InventoryOverview = overview.data
  const group = (g: string) => data.metrics.filter(m => m.group === g)
  const cards = (list: InventoryMetric[], cols = 'md:grid-cols-2 xl:grid-cols-3') => <div className={`grid gap-3 ${cols}`}>
    {list.map(m => <MetricCard
      key={m.id}
      metric={m}
      onChart={showChart}
    />)}
  </div>

  return (
    <div className="space-y-4">
      {header}
      <ApiWeeklyPanel />
      {data.point_in_time ? <p
        role="status"
        className="rounded-lg border border-amber/30 bg-amber/5 px-3 py-2 text-xs text-amber"
      >{provenance === 'strict' ? 'Strict point-in-time' : 'Reconstructed'} view as of {formatDate(data.as_of.slice(
        0,
        10
      ))}.</p> : null}
      <TightnessPanel t={data.tightness} />
      {data.point_in_time ? null : <RelatedReadings topics={['inventories', 'physical']} highlight="inventory_intel" />}
      <Section
        sources={['eia_weekly']}
        title="Crude"
        note="Cushing is part of US commercial crude, shown separately because it is the WTI delivery point."
      >
        {cards(
          group('crude'),
          'md:grid-cols-2'
        )}
      </Section>
      <Section sources={['eia_weekly']} title="Refined products">{cards(group('products'))}</Section>
      {group('cover').length ? (
        <Section sources={['eia_petroleum']} title="US days of supply"
          note="Weekly EIA inventory cover uses the agency’s own denominator for each product. Compare each series with its own seasonal history.">
          {cards(group('cover'))}
        </Section>
      ) : null}
      <div className="grid gap-4 lg:grid-cols-2">
        <Section
          sources={['eia_weekly']}
          title="Strategic Petroleum Reserve"
          note="Government stocks — policy-driven, never added to commercial stocks."
        >
          {cards(
            group('strategic'),
            ''
          )}
        </Section>
        <Section sources={['steo', 'jodi']} title="OECD and global" note="Monthly, reported with a lag.">
          <div className="grid gap-3">
            {cards(group('oecd'), '')}
            {data.unavailable.map(u => <div
              key={u.id}
              className="rounded-lg border border-dashed border-edge p-3"
            >
              <p className="text-sm font-semibold text-white">
                {u.label}
              </p>
              <p className="mt-1 text-xs leading-5 text-muted">
                {u.reason}
              </p>
            </div>)}
          </div>
        </Section>
      </div>
      {globalStocks}
      <RegionalCrudeInventories asOf={asOf} />
      <EuCrudeInventories asOf={asOf} />
      <EuCrudeBreakdownPanel asOf={asOf} />
      <SeasonalPanel metricId={metric} setMetric={setMetric} window={window} setWindow={setWindow} asOf={asOf} provenance={provenance} metrics={data.metrics} />
      <NotesPanel notes={data.interpretation} metrics={data.metrics} />
      <SurprisePanel tables={data.surprises} />
      <FlowsPanel flows={data.flows} balance={data.crude_balance} />
      <Panel
        sources={[
          'eia_weekly',
          'jodi',
          'steo'
        ]}
        title="Data quality and method"
        aside={<Link
          to="/data-sources"
          className="text-accent-text hover:underline"
        >Data sources</Link>}
      >
        <div className="space-y-2 p-4 text-[11px] leading-5 text-muted">
          {data.quality.map((q, i) => <p key={i}>• {q}</p>)}
          {data.metrics.filter((m): m is AvailableMetric => m.available && !!m.vintage.note).map(m => <p key={m.id}>• {m.label}: {m.vintage.note} Newest release {m.vintage.newest_release}; {m.vintage.releases_used} releases used.</p>)}
          <p>• Percentiles, seasonal averages and bands use only earlier years of the same series and scope. Computed {formatDate(data.generated_at.slice(
            0,
            10
          ))}.</p>
        </div>
      </Panel>
    </div>
  )
}
