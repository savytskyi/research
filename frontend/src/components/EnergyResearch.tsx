import { sourceHealthRows } from '../../shared/lib/sourceHealth'
import { countryHeadlines, headlineEligible, headlineOrder } from '../lib/headlines'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { EnergyCatalog, EnergySeries } from '../../shared/types/energy'
import { energyApi, availableRanges, rangePoints, type EnergyOverview } from '../lib/energy'
import { periodLabel, priorPeriod, rankChanges, type ComparisonBasis, type RankMode } from '../lib/energyExplorer'
import { SegmentedControl } from './Controls'
import { Methodology, changeTone, compareHref, useSelectedCountries } from './EnergyExplorer'
import { displayUnit, mergeHistory, percentile5y, netHistory, loadHistories, balanceCohort } from '../lib/research'
import { useApi } from '../hooks/useApi'
import { EnergyHistoryChart } from './EnergyHistoryChart'
import { TimeSeriesChart } from './TimeSeriesChart'
import { LoadingState, ErrorState } from './LoadingState'
import { DataFreshness } from './DataFreshness'
import { localNumber, type Reading } from '../lib/numbers'
const colors = ['#4cc9f0', '#f59e0b', '#22c55e', '#a78bfa', '#f97316', '#e2e8f0', '#ec4899']
const number = (value: Reading) => localNumber(value, 2, 'N/A')

export function ResearchHistory({ series, catalog }: { series: EnergySeries; catalog: EnergySeries[] }) {
  const result = useApi(signal => energyApi.history(series.id, signal), [series.id])
  if (result.loading) return <LoadingState />
  if (result.error || !result.data) return <ErrorState message={result.error || 'History unavailable'} />
  return <>
    <p
      className="text-xs text-muted"
      title="Empirical rank against prior five years; at least 80% coverage and five-year span required. Seasonal patterns can affect this rank."
    >5Y percentile of latest observation: <strong className="text-foreground">
        {number(percentile5y(result.data))}
      </strong></p>
    <EnergyHistoryChart
      key={series.id}
      history={result.data}
      catalog={catalog}
    />
  </>
}

export function CountryOverview({ series }: { series: EnergySeries[] }) {
  const [selected, setSelected] = useState('')
  const candidates = series.filter(headlineEligible)
  const heads = countryHeadlines(series)
  const active = heads.find(s => s.id === selected) || heads[0]
  return <section className="space-y-3">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 className="text-sm font-semibold">Country oil balance summary</h2>
      <DataFreshness sources={['jodi']} />
      <span className="text-[11px] text-muted">Select a card for history and source comparison</span>
    </div>
    <Methodology>
      <p>Each card retains its own date, frequency, definition and source. Annual structural observations are not current monthly estimates.</p>
    </Methodology>
    <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-5">
      {heads.map(s => <button
        key={s.id}
        onClick={() => setSelected(s.id)}
        aria-pressed={s.id === active?.id}
        title={`${s.title} · ${s.scope}`}
        className={`rounded-lg border p-2.5 text-left transition hover:border-accent/40 ${s.id === active?.id ? 'border-accent/50 bg-accent/5' : 'border-edge bg-panel'}`}
      >
      <span className="block truncate text-[11px] font-medium capitalize text-muted">{s.metric.replaceAll('_', ' ')} · {s.product.replaceAll('_', ' ')}</span>
      <span className="block text-base font-semibold tabular-nums text-white">{number(s.summary?.latest_value)} <span className="text-xs font-normal text-muted">
          {displayUnit(s.unit)}
        </span></span>
      <span className="block text-[11px] tabular-nums">
          <span className={changeTone(s.summary?.yoy_pct)}>YoY {s.summary?.yoy_pct == null ? 'N/A' : `${s.summary.yoy_pct > 0 ? '+' : ''}${number(s.summary.yoy_pct)}%`}</span>
          <span className="text-muted"> · 5Y pct {number(s.summary?.percentile_5y)}</span>
        </span>
      <span className="block truncate text-[11px] text-muted">{s.source} · {s.frequency} · {periodLabel(
          s.summary?.latest_date,
          s.frequency
        )}{s.freshness_status && s.freshness_status !== 'fresh' ? <span className="text-amber-300"> · {s.freshness_status}</span> : null}</span>
      </button>)}
    </div>
    <NetSummary series={candidates} />
    {active ? <ResearchHistory key={active.id} series={active} catalog={series} /> : <p>No headline observations available.</p>}
  </section>
}

function NetSummary({ series }: { series: EnergySeries[] }) {
  const [open, setOpen] = useState(false)
  const imports = series.filter(s => s.product === 'crude' && s.metric === 'imports').sort(headlineOrder).find(s => series.some(e => e.metric === 'exports' && balanceCohort(e) === balanceCohort(s)))
  const exports = imports && series.find(s => s.metric === 'exports' && balanceCohort(s) === balanceCohort(imports))
  const result = useApi(signal => imports && exports ? loadHistories([imports,exports],id => energyApi.chart(id, signal)) : Promise.resolve([]), [imports?.id,exports?.id])
  if (result.loading) return <LoadingState />
  if (result.error) return <ErrorState message={result.error} />
  const net = netHistory(result.data || [])
  return net ? <details
    className="rounded-lg border border-edge px-3 py-2 text-sm"
    onToggle={e => setOpen(e.currentTarget.open)}
  >
    <summary>Net crude imports: {number(net.meta.summary?.latest_value)} {displayUnit(net.meta.unit)} · {net.meta.summary?.latest_date || 'N/A'} · {net.meta.frequency} · {net.meta.source} · YoY {number(net.meta.summary?.yoy_pct)}% · {net.meta.freshness_status} · sync {net.meta.sync_status}</summary>
    {open ? <EnergyHistoryChart history={net} /> : null}
  </details> : null
}

function BalanceChart({ series }: { series: EnergySeries[] }) {
  const ids = series.map(s => s.id).join(',')
  const histories = useApi(signal => loadHistories(series, id => energyApi.chart(id, signal)), [ids])
  const [hidden, setHidden] = useState<string[]>([])
  const [range, setRange] = useState('MAX')
  if (histories.loading) return <LoadingState />
  if (histories.error || !histories.data) return <ErrorState message={histories.error || 'Balance unavailable'} />
  const net = netHistory(histories.data)
  const all = net ? [...histories.data, net] : histories.data
  const plotted = all.map(h => h.meta)
  const merged = mergeHistory(all)
  const ranged = rangePoints(merged.map(p => ({ ...p, value: null })), range)
  return <section className="space-y-3">
    <div className="flex flex-wrap gap-3">
      {plotted.map((s,i) => <label
        key={s.id}
        style={{ color: colors[i % colors.length] }}
      ><input
          type="checkbox"
          checked={!hidden.includes(s.id)}
          onChange={() => setHidden(hidden.includes(s.id) ? hidden.filter(id => id !== s.id) : [
            ...hidden,
            s.id
          ])}
        /> {s.title}</label>)}
    </div>
    <label>Range <select
      className="bg-ink p-2"
      value={range}
      onChange={e => setRange(e.target.value)}
    >
      {availableRanges(
        [],
        series[0].frequency
      ).map(r => <option
        key={r}
        value={r}
      >
        {r === 'MAX' ? 'All' : r}
      </option>)}
    </select></label>
    <TimeSeriesChart
      data={ranged}
      series={plotted.map((s,i) => ({
        key:s.id,
        name:s.title,
        color:colors[i % colors.length]
      })).filter(s => !hidden.includes(s.key))}
      unit={displayUnit(series[0].unit)}
      lineType="linear"
      numericTimeAxis
    />
  </section>
}
export function CountryBalance({ series, products = false }: { series: EnergySeries[]; products?: boolean }) {
  const [selected, setSelected] = useState('')
  const eligible = series.filter(s => s.commodity === 'oil' && [
    'production',
    'consumption',
    'product_supplied',
    'imports',
    'exports',
    'net_imports',
    'net_exports',
    'throughput',
    'stocks',
    'stock_change'
  ].includes(s.metric) && (!products || ![
    'crude',
    'crude_and_feedstocks',
    'total_oil',
    'total_petroleum_products'
  ].includes(s.product)))
  const groups = new Map<string, EnergySeries[]>()
  eligible.forEach(s => {
    const key = balanceCohort(s) + (s.metric === 'stocks' ? '/stocks' : '/flows')
    groups.set(key, [...(groups.get(key) || []), s])
  })
  const keys = [...groups.keys()].sort((a,b) => Number(a.endsWith('/stocks')) - Number(b.endsWith('/stocks')) || Number(groups.get(a)![0].frequency === 'annual') - Number(groups.get(b)![0].frequency === 'annual') || groups.get(b)!.length - groups.get(a)!.length || a.localeCompare(b))
  const key = groups.has(selected) ? selected : keys[0]
  const chosen = groups.get(key) || []
  return <section className="space-y-3">
    <h2 className="text-sm font-semibold">
      {products ? 'Product balances' : 'Historical oil balance components'}
    </h2>
    <DataFreshness sources={['jodi']} />
    <Methodology>
      <p>Compare components within one source, product, scope, frequency and unit. Stocks have separate charts. These are
        reported components, not a reconciled balance; crude production and total-products demand have different definitions.</p>
    </Methodology>
    {chosen.length ? <>
      <label>Definition <select
        className="block w-full bg-ink p-3"
        value={key}
        onChange={e => setSelected(e.target.value)}
      >
        {keys.map(k => {
          const s = groups.get(k)![0]
          return <option
            key={k}
            value={k}
          >{s.product} · {s.source} · {s.frequency} · {displayUnit(s.unit)} · {s.scope} · {k.endsWith('/stocks') ? 'stocks' : 'flows'}</option>
        })}
      </select></label>
      <BalanceChart
        key={key}
        series={chosen}
      />
    </> : <p>No applicable balance observations.</p>}
  </section>
}

export function SourceHealth({ catalog }: { catalog: EnergyCatalog }) {
  const extra = useApi(energyApi.health)
  const rows = sourceHealthRows(catalog, extra.data || {})
  return <section className="space-y-3">
    <h2 className="text-sm font-semibold">Data Sources / Health</h2>
    <Methodology>
      <p>Counts include bilateral observations. Collection status and data freshness are independent; cached coverage does not
        establish upstream success. External event feeds use sync age separately from event dates.</p>
    </Methodology>
    {extra.error ? <ErrorState message={extra.error} /> : null}
    <div className="overflow-x-auto">
      <table className="w-full text-left text-xs">
        <thead className="text-muted">
          <tr>
            {[
              'Source',
              'Latest observation',
              'Last successful input sync',
              'Frequency',
              'Status',
              'Records',
              'Errors / warnings'
            ].map(h => <th
              className="px-2 py-1.5 font-medium"
              key={h}
            >
              {h}
            </th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map(row => <tr
            className="border-t border-edge/60"
            key={row.source}
          >
            <td className="px-2 py-1.5">
              {row.source}
            </td>
            <td>
              {row.latest || 'N/A'}
            </td>
            <td>
              {row.lastSync || 'N/A'}
            </td>
            <td>
              {row.frequency || 'N/A'}
            </td>
            <td className={row.warning ? 'text-amber-300' : ''}>
              {row.status}
            </td>
            <td>
              {row.records?.toLocaleString() ?? 'N/A'}
            </td>
            <td>
              {row.detail}
            </td>
          </tr>)}
        </tbody>
      </table>
    </div>
  </section>
}

const rankingMetrics = [
  [
    'production',
    'Production'
  ],
  [
    'consumption',
    'Consumption'
  ],
  [
    'imports',
    'Imports'
  ],
  [
    'exports',
    'Exports'
  ],
  [
    'stocks',
    'Stocks'
  ],
  [
    'rig_count',
    'Rigs'
  ]
] as const
const rankModes: Array<{ value: RankMode; label: (metric: string) => string }> = [
  { value: 'increase', label: () => 'Largest increases' }, { value: 'decline', label: () => 'Largest declines' },
  { value: 'unusual', label: () => 'Unusual changes' }, { value: 'level', label: m => m === 'production' ? 'Largest producers' : 'Largest level' },
  { value: 'tight', label: () => 'Lowest 5Y percentile' },
]
const bases: Array<{
  value: ComparisonBasis;
  label: string
}> = [
    {
      value: 'previous',
      label: 'vs previous period'
    },
    {
      value: '1y',
      label: 'vs 1 year earlier'
    },
    {
      value: '5y',
      label: 'vs 5 years earlier'
    }
  ]

/** One ranking panel for every source: pick the definition instead of repeating rankings per source section. */
export function GlobalOverview({ catalog, initialMetric = 'production', source }: { catalog: EnergyCatalog; initialMetric?: string; source?: string }) {
  const [metric, setMetric] = useState(initialMetric)
  const [selection, setSelection] = useState('')
  const [mode, setMode] = useState<RankMode>('increase')
  const [basis, setBasis] = useState<ComparisonBasis>('1y')
  const [period, setPeriod] = useState('')
  const groups = (catalog.overview_groups || []).filter(group => group.metric === metric)
  const headline = (product: string) => ['crude', 'crude_and_condensate', 'total_oil', 'total_liquids', 'total_petroleum_products'].includes(product)
  const preferred = [...groups].sort((a,b) => Number(b.source === source) - Number(a.source === source) || Number(headline(b.product)) - Number(headline(a.product)) || Number(b.frequency === 'monthly') - Number(a.frequency === 'monthly') || b.count-a.count || a.key.localeCompare(b.key))[0]
  const key = groups.some(group => group.key === selection) ? selection : preferred?.key || ''
  const chosen = groups.find(group => group.key === key)
  const selectedPeriod = chosen?.periods.includes(period) ? period : chosen?.periods[0] || ''
  return <section className="space-y-3 rounded-xl border border-edge bg-panel p-3 lg:p-4" aria-label="Country rankings">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-sm font-semibold">Country rankings · what moved</h2>
      <DataFreshness sources={['jodi', 'eia_international']} />
      <SegmentedControl
        label="Ranking metric"
        value={metric}
        onChange={m => {
          setMetric(m)
          setSelection('')
          setPeriod('')
        }}
        options={rankingMetrics.map(([value, label]) => ({
          value,
          label
        }))}
      />
    </div>
    <div className="flex flex-wrap items-center gap-2">
      <SegmentedControl label="Rank by" value={mode} onChange={setMode} options={rankModes.map(m => ({ value: m.value, label: m.label(metric) }))} />
      <SegmentedControl label="Comparison period" value={basis} onChange={setBasis} options={bases} />
    </div>
    <div className="grid gap-2 md:grid-cols-[1fr_auto]">
      <label className="text-[11px] text-muted">Definition<select
        className="mt-0.5 block w-full rounded-md border border-edge bg-ink px-2 py-1.5 text-xs text-foreground"
        value={key}
        onChange={e => {
          setSelection(e.target.value)
          setPeriod('')
        }}
      >
        {groups.map(group => <option
          key={group.key}
          value={group.key}
        >{group.source} · {group.product.replaceAll(
          '_',
          ' '
        )} · {group.frequency} · {group.unit} · {group.scope} · {group.count} countries</option>)}
      </select></label>
      {chosen ? <label className="text-[11px] text-muted">As of<select
        className="mt-0.5 block rounded-md border border-edge bg-ink px-2 py-1.5 text-xs text-foreground"
        value={selectedPeriod}
        onChange={e => setPeriod(e.target.value)}
      >
        {chosen.periods.map(p => <option
          key={p}
          value={p}
        >
          {periodLabel(
            p,
            chosen.frequency
          )}
        </option>)}
      </select></label> : null}
    </div>
    {chosen ? <PreparedRanking
      key={`${key}/${selectedPeriod}/${basis}`}
      group={chosen}
      period={selectedPeriod}
      basis={basis}
      mode={mode}
      countries={catalog.countries}
    /> : <p className="text-xs text-muted">No normalized country ranking available for this metric.</p>}
    <Methodology>
      <p>Rankings use synchronized country coverage at an exact common period. Changes compare each country with its own value
        at the exact prior period of the same definition; missing countries are excluded, never treated as zero.</p>
      <p>Unusual changes rank the percent change by its distance from the cross-country median in robust standard deviations
        (median absolute deviation × 1.4826). The 5Y percentile is an empirical rank of the latest level against the
        prior five years and describes stock levels, not days of demand cover.</p>
    </Methodology>
  </section>
}

type RankSort = 'default' | 'country' | 'value' | 'abs' | 'pct' | 'score' | 'percentile'
function PreparedRanking({ group, period, basis, mode, countries }: {
  group: EnergyOverview['groups'][number];
  period: string;
  basis: ComparisonBasis;
  mode: RankMode;
  countries: Array<{
    iso2: string;
    display_name: string
  }>
}) {
  const prior = priorPeriod(group.periods, period, basis)
  const result = useApi(
    (signal) => Promise.all([
      energyApi.overview(
        group.key,
        period, signal
      ),
      prior ? energyApi.overview(
        group.key,
        prior, signal
      ) : Promise.resolve(null)
    ]),
    [
      group.key,
      period,
      prior
    ]
  )
  const [query, setQuery] = useState('')
  const [sort, setSort] = useState<{ key: RankSort; desc: boolean }>({ key: 'default', desc: true })
  const [showAll, setShowAll] = useState(false)
  const { selected, toggle } = useSelectedCountries()
  if (result.loading) return <LoadingState label="Loading ranking…" />
  if (result.error || !result.data) return <ErrorState message={result.error || 'Ranking unavailable'} />
  const [current, before] = result.data
  const name = (iso2: string | null) => countries.find(c => c.iso2 === iso2)?.display_name || iso2 || '—'
  const needsPrior = ['increase', 'decline', 'unusual'].includes(mode)
  let rows = rankChanges(current.rows || [], before?.rows || [], mode)
  if (query.trim()) rows = rows.filter(r => `${name(r.meta.country)} ${r.meta.country}`.toLowerCase().includes(query.trim().toLowerCase()))
  if (sort.key !== 'default') {
    const value = (r: typeof rows[number]) => sort.key === 'country' ? name(r.meta.country) : r[sort.key as 'value' | 'abs' | 'pct' | 'score' | 'percentile']
    rows = [...rows].sort((a, b) => {
      const x = value(a), y = value(b)
      if (x == null) return 1
      if (y == null) return -1
      const order = typeof x === 'string' ? x.localeCompare(String(y)) : x - (y as number)
      return sort.desc ? -order : order
    })
  }
  const unit = displayUnit(group.unit)
  const header = (key: RankSort, label: string, right = true) => <th className={`px-2 py-1.5 font-medium ${right ? 'text-right' : ''}`}>
    <button
      type="button"
      className={`hover:text-foreground ${sort.key === key ? 'text-foreground' : ''}`}
      onClick={() => setSort(s => ({
        key,
        desc: s.key === key ? !s.desc : key !== 'country'
      }))}
    >
      {label}
      {sort.key === key ? (sort.desc ? ' ↓' : ' ↑') : ''}
    </button>
  </th>
  const visible = showAll ? rows : rows.slice(0, 20)
  return <div className="space-y-2">
    <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted">
      <input
        aria-label="Search ranking"
        className="w-full rounded-md border border-edge bg-ink px-2 py-1 text-xs text-foreground sm:w-48"
        placeholder="Search country"
        value={query}
        onChange={e => setQuery(e.target.value)}
      />
      <span>{periodLabel(
        period,
        group.frequency
      )} {prior ? `vs ${periodLabel(
        prior,
        group.frequency
      )}` : '· no exact comparison period published'} · {rows.length} countries · {unit}</span>
      {selected.length ? <Link
        className="ml-auto text-accent-text"
        to={compareHref(
          selected,
          group.metric === 'rig_count' ? undefined : group.metric
        )}
      >Compare {selected.length} selected →</Link> : null}
    </div>
    {needsPrior && !prior ? <p className="text-xs text-amber-300">The chosen comparison period is not published for this definition. Try another comparison period.</p> : null}
    <div className="overflow-x-auto"><table className="w-full min-w-[620px] text-left text-xs tabular-nums">
      <thead className="text-muted">
        <tr>
          <th className="w-8 px-2 py-1.5 font-medium">#</th>
          {header(
            'country',
            'Country',
            false
          )}
          {header(
            'value',
            periodLabel(
              period,
              group.frequency
            )
          )}
          <th className="px-2 py-1.5 text-right font-medium">
            {prior ? periodLabel(
              prior,
              group.frequency
            ) : 'Prior'}
          </th>
          {header(
            'abs',
            'Change'
          )}
          {header(
            'pct',
            '%'
          )}
          {header(
            'score',
            'Unusual σ'
          )}
          {header(
            'percentile',
            '5Y pct'
          )}
          <th className="px-2 py-1.5 text-right font-medium">Compare</th>
        </tr>
      </thead>
      <tbody>{visible.map((r, i) => <tr key={r.meta.id} className="border-t border-edge/60 hover:bg-white/[.03]">
        <td className="px-2 py-1.5 text-muted">{i + 1}</td>
        <td className="px-2 py-1.5">
          <Link
            className="text-foreground hover:text-accent-text"
            to={`/energy/countries/${r.meta.country}`}
          >
            {name(r.meta.country)}
          </Link>
        </td>
        <td className="px-2 py-1.5 text-right">{number(r.value)}</td>
        <td className="px-2 py-1.5 text-right text-muted">{number(r.prior)}</td>
        <td className={`px-2 py-1.5 text-right ${changeTone(r.abs)}`}>{r.abs == null ? 'N/A' : `${r.abs > 0 ? '+' : ''}${number(r.abs)}`}</td>
        <td className={`px-2 py-1.5 text-right ${changeTone(r.pct)}`}>{r.pct == null ? 'N/A' : `${r.pct > 0 ? '+' : ''}${r.pct.toFixed(1)}%`}</td>
        <td className={`px-2 py-1.5 text-right ${r.score != null && Math.abs(r.score) >= 3 ? 'text-amber-300' : 'text-muted'}`}>
          {r.score == null ? 'N/A' : r.score.toFixed(1)}
        </td>
        <td className="px-2 py-1.5 text-right text-muted">{r.percentile == null ? 'N/A' : r.percentile.toFixed(0)}</td>
        <td className="px-2 py-1.5 text-right">
          {r.meta.country ? <input
            type="checkbox"
            aria-label={`Compare ${name(r.meta.country)}`}
            checked={selected.includes(r.meta.country)}
            onChange={() => toggle(r.meta.country!)}
          /> : null}
        </td>
      </tr>)}</tbody>
    </table></div>
    {rows.length > 20 ? <button
      type="button"
      className="text-xs text-accent-text"
      onClick={() => setShowAll(!showAll)}
    >
      {showAll ? 'Show top 20' : `Show all ${rows.length}`}
    </button> : null}
  </div>
}
