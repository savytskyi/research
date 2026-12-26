import { storePreference } from '../lib/browserPreferences.ts'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import type { Country, EnergySeries } from '../../shared/types/energy'
import { useApi } from '../hooks/useApi'
import { availableRanges, energyApi, rangePoints } from '../lib/energy'
import { defaultRange, periodLabel, pushRecent, regionsOf, searchCountries, toggleCode, windowChange } from '../lib/energyExplorer'
import { cohort, displayUnit, loadHistories, mergeHistory, preference } from '../lib/research'
import { SegmentedControl } from './Controls'
import { LoadingState, ErrorState } from './LoadingState'
import { TimeSeriesChart } from './TimeSeriesChart'
import { localNumber } from '../lib/numbers.ts'

const colors = ['#4cc9f0', '#f59e0b', '#22c55e', '#a78bfa', '#f97316', '#ec4899']
const signed = (v: number | null | undefined, digits = 2) => v == null ? '—' : `${v > 0 ? '+' : ''}${localNumber(v, digits)}`
export const changeTone = (v: number | null | undefined) => v == null || v === 0 ? 'text-muted' : v > 0 ? 'text-positive' : 'text-negative'

/** Collapsed methodology / documentation. Provenance and freshness stay outside it. */
export function Methodology({ children, label = 'Methodology & definitions' }: { children: React.ReactNode; label?: string }) {
  return <details className="group text-xs text-muted">
    <summary className="inline-flex cursor-pointer select-none items-center gap-1 text-[11px] font-medium text-muted hover:text-foreground">
      <span className="transition group-open:rotate-90">▸</span>{label}</summary>
    <div className="mt-2 max-w-4xl space-y-2 border-l border-edge pl-3 leading-5">{children}</div>
  </details>
}

// Per-viewer conveniences only; the page works identically when storage is unavailable.
const storageEvent = 'energy-explorer-storage'
function readList(key: string): string[] {
  try {
    const value = JSON.parse(localStorage.getItem(key) || '[]')
    return Array.isArray(value) ? value.filter(v => typeof v === 'string') : []
  } catch {
    return []
  }
}
function useStoredList(key: string): [string[], (next: string[]) => void] {
  const [list, setList] = useState(() => readList(key))
  useEffect(() => {
    const sync = () => setList(readList(key))
    window.addEventListener(storageEvent, sync)
    window.addEventListener('storage', sync)
    return () => {
      window.removeEventListener(storageEvent, sync)
      window.removeEventListener('storage', sync)
    }
  }, [key])
  const update = useCallback((next: string[]) => {
    setList(next)
    try {
      storePreference(key, JSON.stringify(next))
    } catch { /* storage blocked */ }
    window.dispatchEvent(new Event(storageEvent))
  }, [key])
  return [list, update]
}
export function useRecentCountries() {
  const [recent, setRecent] = useStoredList('energy.recentCountries')
  const recentRef = useRef(recent)
  recentRef.current = recent
  const addRecent = useCallback((iso2: string) => {
    if (recentRef.current[0] !== iso2) setRecent(pushRecent(recentRef.current, iso2))
  }, [setRecent])
  return { recent, addRecent }
}
export function useSelectedCountries() {
  const [selected, setSelected] = useStoredList('energy.selectedCountries')
  const selectedRef = useRef(selected)
  selectedRef.current = selected
  const toggle = useCallback((iso2: string) => setSelected(toggleCode(selectedRef.current, iso2)), [setSelected])
  return { selected, setSelected, toggle }
}

export function compareHref(codes: string[], metric?: string) {
  const params = new URLSearchParams()
  if (codes.length) params.set('compare', codes.join(','))
  if (metric) params.set('metric', metric)
  const query = params.toString().replaceAll('%2C', ',')
  return `/energy/countries${query ? `?${query}` : ''}`
}

function Chip({ children, onRemove, to, active }: { children: React.ReactNode; onRemove?: () => void; to?: string; active?: boolean }) {
  const body = to ? <Link to={to} className="hover:text-white">{children}</Link> : <span>{children}</span>
  return <span className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] ${active ? 'border-accent/40 bg-accent/10 text-accent-text' : 'border-edge bg-ink/60 text-subtle'}`}>
    {body}{onRemove ? <button type="button" onClick={onRemove} className="text-muted hover:text-white" aria-label="Remove">×</button> : null}</span>
}

/** Searchable country selector with region filter, recent countries and a comparison basket. */
export function CountryPicker({ countries, counts, section, current }: {
  countries: Country[];
  counts?: Map<string, number>;
  section?: string;
  current?: string
}) {
  const navigate = useNavigate()
  const [query, setQuery] = useState('')
  const [region, setRegion] = useState('')
  const [open, setOpen] = useState(false)
  const [cursor, setCursor] = useState(0)
  const { recent } = useRecentCountries()
  const { selected, toggle, setSelected } = useSelectedCountries()
  const box = useRef<HTMLDivElement>(null)
  const byCode = useMemo(() => new Map(countries.map(c => [c.iso2, c])), [countries])
  const withData = useMemo(() => counts && counts.size ? countries.filter(c => (counts.get(c.iso2) || 0) > 0) : countries, [countries, counts])
  const results = useMemo(() => searchCountries(withData, query, region).slice(0, 12), [withData, query, region])
  useEffect(() => {
    const close = (event: MouseEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [])
  const href = (iso2: string) => `/energy/countries/${iso2}${section && section !== 'overview' ? `/${section}` : ''}`
  const go = (c: Country) => {
    setOpen(false)
    setQuery('')
    navigate(href(c.iso2))
  }
  const name = (iso2: string) => byCode.get(iso2)?.display_name || iso2
  return <div ref={box} className="relative w-full space-y-2 lg:w-[420px]">
    <div className="flex gap-1.5">
      <select
        aria-label="Region filter"
        className="rounded-md border border-edge bg-ink px-2 py-1.5 text-xs text-subtle"
        value={region}
        onChange={e => {
          setRegion(e.target.value)
          setOpen(true)
        }}
      >
        <option value="">All regions</option>{regionsOf(withData).map(r => <option key={r}>{r}</option>)}
      </select>
      <input role="combobox" aria-expanded={open} aria-controls="country-picker-results" aria-label="Find a country"
        className="min-w-0 flex-1 rounded-md border border-edge bg-ink px-3 py-1.5 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none"
        placeholder="Find country — name or ISO code" value={query}
        onFocus={() => setOpen(true)} onChange={e => {
          setQuery(e.target.value)
          setCursor(0)
          setOpen(true)
        }}
        onKeyDown={e => {
          if (e.key === 'ArrowDown') {
            e.preventDefault()
            setCursor(c => Math.min(c + 1, results.length - 1))
          }
          else if (e.key === 'ArrowUp') {
            e.preventDefault()
            setCursor(c => Math.max(c - 1, 0))
          }
          else if (e.key === 'Enter' && results[cursor]) go(results[cursor])
          else if (e.key === 'Escape') setOpen(false)
        }} />
    </div>
    {open ? <ul
      id="country-picker-results"
      role="listbox"
      className="absolute left-0 right-0 top-9 z-20 max-h-80 overflow-auto rounded-md border border-edge bg-panel py-1 text-sm shadow-panel"
    >
      {results.length ? results.map((c, i) => <li
        key={c.iso2}
        role="option"
        aria-selected={i === cursor}
        className={`flex items-center gap-2 px-3 py-1.5 ${i === cursor ? 'bg-white/5' : ''}`}
        onMouseEnter={() => setCursor(i)}
      >
        <button
          type="button"
          className="min-w-0 flex-1 truncate text-left"
          onClick={() => go(c)}
        >{c.display_name} <span className="text-xs text-muted">{c.iso2} · {c.region}{counts?.get(c.iso2) ? ` · ${counts.get(c.iso2)} series` : ''}</span></button>
        <button
          type="button"
          className={`shrink-0 rounded px-1.5 text-[11px] ${selected.includes(c.iso2) ? 'text-accent-text' : 'text-muted hover:text-foreground'}`}
          onClick={() => toggle(c.iso2)}
          aria-pressed={selected.includes(c.iso2)}
        >
          {selected.includes(c.iso2) ? '✓ compare' : '+ compare'}
        </button>
      </li>) : <li className="px-3 py-2 text-xs text-muted">No matching country with synchronized data.</li>}
      <li className="border-t border-edge px-3 pt-1.5 text-xs">
        <Link
          className="text-accent-text"
          to="/energy/countries"
          onClick={() => setOpen(false)}
        >Full country directory →</Link>
      </li>
    </ul> : null}
    {recent.filter(code => code !== current).length || selected.length ? <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
      {recent.filter(code => code !== current).length ? <>
        <span>Recent</span>
        {recent.filter(code => code !== current).slice(
          0,
          5
        ).map(code => <Chip
          key={code}
          to={href(code)}
        >
          {name(code)}
        </Chip>)}
      </> : null}
      {selected.length ? <>
        <span className="ml-1">Compare</span>
        {selected.map(code => <Chip
          key={code}
          active
          onRemove={() => toggle(code)}
        >
          {name(code)}
        </Chip>)}
        <Link className="font-medium text-accent-text" to={compareHref(selected)}>Open comparison →</Link>
        <button type="button" className="text-muted hover:text-foreground" onClick={() => setSelected([])}>clear</button>
      </> : null}
    </div> : null}
  </div>
}

/** Complete directory as a dense, filterable table. */
export function CountryDirectory({ countries, counts }: { countries: Country[]; counts: Map<string, number> }) {
  const [query, setQuery] = useState('')
  const [region, setRegion] = useState('')
  const [onlyData, setOnlyData] = useState(true)
  const { selected, toggle } = useSelectedCountries()
  const rows = searchCountries(onlyData ? countries.filter(c => (counts.get(c.iso2) || 0) > 0) : countries, query, region)
  return <section className="rounded-xl border border-edge bg-panel" aria-label="Country directory">
    <div className="flex flex-wrap items-center gap-2 border-b border-edge p-3">
      <h2 className="mr-auto text-sm font-semibold">Country directory <span className="font-normal text-muted">· {rows.length} of {countries.length}</span></h2>
      <input
        aria-label="Filter countries"
        className="w-full rounded-md border border-edge bg-ink px-3 py-1.5 text-sm sm:w-56"
        placeholder="Filter by name, ISO, region"
        value={query}
        onChange={e => setQuery(e.target.value)}
      />
      <label className="flex items-center gap-1.5 text-xs text-muted"><input
        type="checkbox"
        checked={onlyData}
        onChange={e => setOnlyData(e.target.checked)}
      /> With data only</label>
    </div>
    <div className="border-b border-edge px-3 py-2">
      <SegmentedControl
        label="Region"
        value={region}
        onChange={setRegion}
        options={[
          {
            value: '',
            label: 'All'
          },
          ...regionsOf(countries).map(r => ({
            value: r,
            label: r
          }))
        ]}
      />
    </div>
    <div className="max-h-[70vh] overflow-auto">
      <table className="w-full text-left text-xs">
        <thead className="sticky top-0 bg-panel text-muted"><tr>
          <th className="px-3 py-2 font-medium">Country</th>
          <th className="px-2 py-2 font-medium">ISO</th>
          <th className="hidden px-2 py-2 font-medium sm:table-cell">Region</th>
          <th className="hidden px-2 py-2 font-medium md:table-cell">Subregion</th>
          <th className="px-2 py-2 text-right font-medium">Series</th>
          <th className="px-3 py-2 text-right font-medium">Compare</th>
        </tr></thead>
        <tbody>{rows.map(c => <tr key={c.iso2} className="border-t border-edge/60 hover:bg-white/[.03]">
          <td className="px-3 py-1.5"><Link className="text-foreground hover:text-accent-text" to={`/energy/countries/${c.iso2}`}>{c.display_name}</Link></td>
          <td className="whitespace-nowrap px-2 py-1.5 font-mono text-muted">{c.iso2}<span className="hidden sm:inline"> / {c.iso3}</span></td>
          <td className="hidden px-2 py-1.5 text-muted sm:table-cell">
            {c.region}
          </td>
          <td className="hidden px-2 py-1.5 text-muted md:table-cell">
            {c.subregion || ''}
          </td>
          <td className="px-2 py-1.5 text-right tabular-nums">{counts.get(c.iso2) || 0}</td>
          <td className="px-3 py-1.5 text-right">
            <input
              type="checkbox"
              aria-label={`Compare ${c.display_name}`}
              checked={selected.includes(c.iso2)}
              onChange={() => toggle(c.iso2)}
            />
          </td>
        </tr>)}</tbody>
      </table>
    </div>
  </section>
}

const comparisonMetrics: Array<{ metric: string; label: string; view: string; metrics: string[] }> = [
  { metric: 'production', label: 'Production', view: 'production', metrics: ['production'] },
  { metric: 'consumption', label: 'Consumption', view: 'consumption', metrics: ['consumption', 'product_supplied'] },
  { metric: 'imports', label: 'Imports', view: 'trade', metrics: ['imports'] },
  { metric: 'exports', label: 'Exports', view: 'trade', metrics: ['exports'] },
  { metric: 'stocks', label: 'Stocks', view: 'inventories', metrics: ['stocks'] },
]
const frequencyOrder = ['monthly', 'weekly', 'daily', 'quarterly', 'annual', 'hourly']

/** Group per-country series into identical definitions (source, product, frequency, unit, scope). */
export function comparableCohorts(series: EnergySeries[], codes: string[], metrics: string[]) {
  const groups = new Map<string, Map<string, EnergySeries>>()
  series.filter(s => s.country && codes.includes(s.country) && metrics.includes(s.metric) && s.summary?.latest_value != null && !s.origin_country && !s.destination_country)
    .sort(preference).forEach(s => {
      const key = `${s.metric}|${cohort(s)}`
      const group = groups.get(key) || new Map<string, EnergySeries>()
      if (!group.has(s.country!)) group.set(s.country!, s)
      groups.set(key, group)
    })
  return [...groups.entries()].map(([key, members]) => ({ key, members, sample: [...members.values()][0] }))
    .sort((a, b) => b.members.size - a.members.size || frequencyOrder.indexOf(a.sample.frequency) - frequencyOrder.indexOf(b.sample.frequency) || a.sample.priority - b.sample.priority || a.key.localeCompare(b.key))
}

export function CountryComparison({ codes, countries, metric, onMetric, onRemove }: {
  codes: string[];
  countries: Country[];
  metric: string;
  onMetric: (m: string) => void;
  onRemove: (code: string) => void
}) {
  const spec = comparisonMetrics.find(m => m.metric === metric) || comparisonMetrics[0]
  const catalogs = useApi(signal => Promise.all(codes.map(code => energyApi.catalog(code, spec.view, signal))), [codes.join(','), spec.view])
  const [choice, setChoice] = useState('')
  const name = (iso2: string) => countries.find(c => c.iso2 === iso2)?.display_name || iso2
  const cohorts = useMemo(() => comparableCohorts((catalogs.data || []).flatMap(c => c.series), codes, spec.metrics), [catalogs.data, codes, spec.metrics])
  const chosen = cohorts.find(c => c.key === choice) || cohorts[0]
  return <section className="space-y-3 rounded-xl border border-edge bg-panel p-3 lg:p-4" aria-label="Country comparison">
    <div className="flex flex-wrap items-center gap-2">
      <h2 className="mr-auto text-sm font-semibold">Compare {codes.map(name).join(' · ')}</h2>
      <SegmentedControl
        label="Comparison metric"
        value={spec.metric}
        onChange={m => {
          onMetric(m)
          setChoice('')
        }}
        options={comparisonMetrics.map(m => ({
          value: m.metric,
          label: m.label
        }))}
      />
    </div>
    <div className="flex flex-wrap gap-1.5">
      {codes.map((code, i) => <span
        key={code}
        className="inline-flex items-center gap-1.5 rounded-full border border-edge px-2 py-0.5 text-[11px]"
      >
      <span
          className="h-2 w-2 rounded-full"
          style={{ background: colors[i % colors.length] }}
        />
        <Link
          className="hover:text-accent-text"
          to={`/energy/countries/${code}`}
        >
          {name(code)}
        </Link>
      <button type="button" className="text-muted hover:text-white" onClick={() => onRemove(code)} aria-label={`Remove ${name(code)}`}>×</button>
      </span>)}
    </div>
    {catalogs.loading ? <LoadingState label="Loading comparable series…" /> : catalogs.error ? <ErrorState message={catalogs.error} />
      : !chosen ? <p className="text-xs text-muted">No {spec.label.toLowerCase()} series with numeric observations for these countries.</p> : <>
      <label className="block text-xs text-muted">Definition (only identical source, product, frequency, unit and scope share a chart)
        <select
            className="mt-1 block w-full rounded-md border border-edge bg-ink px-2 py-1.5 text-sm text-foreground"
            value={chosen.key}
            onChange={e => setChoice(e.target.value)}
          >
          {cohorts.map(c => <option
              key={c.key}
              value={c.key}
            >{c.sample.source} · {c.sample.product.replaceAll(
              '_',
              ' '
            )} · {c.sample.frequency} · {displayUnit(c.sample.unit)} · {c.sample.scope} — {c.members.size}/{codes.length} countries</option>)}
        </select></label>
      {chosen.members.size < codes.length ? <p className="text-xs text-amber-300">Not reported in this definition: {codes.filter(c => !chosen.members.has(c)).map(name).join(', ')}. Pick another definition or compare them separately; no substitute source is mixed in.</p> : null}
      <ComparisonChart key={chosen.key} series={codes.map(c => chosen.members.get(c)).filter((s): s is EnergySeries => !!s)} codes={codes} name={name} />
    </>}
  </section>
}

function ComparisonChart({ series, codes, name }: { series: EnergySeries[]; codes: string[]; name: (iso2: string) => string }) {
  const histories = useApi(signal => loadHistories(series, id => energyApi.chart(id, signal)), [series.map(s => s.id).join(',')])
  const frequency = series[0].frequency
  const options = availableRanges([], frequency)
  const [range, setRange] = useState(() => defaultRange(frequency, options))
  const [mode, setMode] = useState<'level' | 'index'>('level')
  if (histories.loading) return <LoadingState label="Loading histories…" />
  if (histories.error || !histories.data) return <ErrorState message={histories.error || 'Histories unavailable'} />
  const windowed = histories.data.map(h => ({ h, points: rangePoints(h.points, range), color: colors[codes.indexOf(h.meta.country || '') % colors.length] }))
  const changes = windowed.map(({ h, points }) => ({ h, change: windowChange(points) }))
  // Index each line to 100 at its own first numeric value in the window.
  const plotted = windowed.map(({ h, points }) => {
    const base = points.find(p => p.value != null)?.value
    return { ...h, points: mode === 'index' ? points.map(p => ({ ...p, value: p.value == null || !base ? null : p.value / Math.abs(base) * 100 })) : points }
  })
  const data = mergeHistory(plotted)
  const unit = mode === 'index' ? 'index' : displayUnit(series[0].unit)
  return <div className="space-y-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <SegmentedControl
        label="Comparison scale"
        value={mode}
        onChange={setMode}
        options={[
          {
            value: 'level',
            label: 'Level'
          },
          {
            value: 'index',
            label: 'Index = 100 at start'
          }
        ]}
      />
      <SegmentedControl
        label="Comparison time range"
        value={range}
        onChange={setRange}
        options={options.map(value => ({
          value,
          label: value === 'MAX' ? 'All' : value
        }))}
      />
    </div>
    <TimeSeriesChart
      data={data}
      series={windowed.map(({ h, color }) => ({
        key: h.meta.id,
        name: name(h.meta.country || ''),
        color
      }))}
      unit={unit}
      height={320}
      lineType="linear"
      numericTimeAxis
    />
    <div className="overflow-x-auto"><table className="w-full min-w-[560px] text-left text-xs tabular-nums">
      <thead className="text-muted">
        <tr>
          <th className="py-1 pr-3 font-medium">Country</th>
          <th className="pr-3 text-right font-medium">Latest</th>
          <th className="pr-3 font-medium">Observation</th>
          <th className="pr-3 text-right font-medium">Window change</th>
          <th className="pr-3 text-right font-medium">%</th>
          <th className="font-medium">Window</th>
        </tr>
      </thead>
      <tbody>{changes.map(({ h, change }) => <tr key={h.meta.id} className="border-t border-edge/60">
        <td className="py-1.5 pr-3"><Link className="hover:text-accent-text" to={`/energy/countries/${h.meta.country}`}>{name(h.meta.country || '')}</Link></td>
        <td className="pr-3 text-right">{localNumber(h.meta.summary?.latest_value)} <span className="text-muted">{displayUnit(h.meta.unit)}</span></td>
        <td className="pr-3">
          {periodLabel(
            h.meta.summary?.latest_date,
            h.meta.frequency
          )}
          {h.meta.freshness_status && h.meta.freshness_status !== 'fresh' ? <span className="ml-1 text-amber-300">· {h.meta.freshness_status}</span> : null}
        </td>
        <td className={`pr-3 text-right ${changeTone(change?.abs)}`}>{signed(change?.abs)}</td>
        <td className={`pr-3 text-right ${changeTone(change?.pct)}`}>{change?.pct == null ? '—' : `${signed(change.pct, 1)}%`}</td>
        <td className="text-muted">{change ? `${periodLabel(change.startDate, h.meta.frequency)} → ${periodLabel(change.endDate, h.meta.frequency)}` : '—'}</td>
      </tr>)}</tbody>
    </table></div>
    <p className="text-[11px] text-muted">Source: {series[0].source} · series {series.map(s => s.source_series_id).filter(Boolean).slice(
      0,
      4
    ).join(', ')}{series.length > 4 ? '…' : ''}. Window change runs from each country's first to last numeric observation in the range. Gaps stay blank.</p>
  </div>
}
