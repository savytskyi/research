import { STOCK_CURRENT, STOCK_PREVIOUS, STOCK_NORM } from '../../lib/researchChartStyle'
import { CompactSegmented } from '../Controls'
import { ChinaCrudeBalance } from '../ChinaCrudeBalance'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { api } from '../../lib/api'
import { useApi } from '../../hooks/useApi'
import { chartRows } from '../../lib/inventoryIntel'
import { ErrorState, LoadingState } from '../LoadingState'
import type { JodiBasket, JodiBasketProduct, SeasonalRow } from '../../../shared/types/inventoryIntel'
import { DataFreshness } from '../DataFreshness'

import { Chip, MONTHS, Panel, PulsePending, SURPLUS, DEFICIT } from './panel'
import { usePanelPulse } from '../../hooks/usePanelPulse'
import { grouped, signed } from '../../lib/numbers'
import { monthLabel } from '../../../shared/lib/format'

// International oil inventories (JODI fixed-country basket) ----------------------------------------------------------
// Inventory Intelligence colours (InventoryIntelPage): current year, previous year, seasonal norm.

function StockTooltip({ active, payload, change, year, window, quantiles }: {
  active?: boolean; payload?: Array<{ payload: SeasonalRow }>; change: boolean; year: number; window: number; quantiles: boolean
}) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  const fmt = (value?: number | null) => value == null ? '—' : change ? `${signed(value, 1)} mb` : `${grouped(value)} mb`
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{row.label} · <span className="font-normal text-muted">
        {change ? 'change vs previous month' : 'end-month closing stocks'}
      </span></p>
      <p>{year}: <b className="font-mono">{row.current == null ? 'not in basket period' : fmt(row.current)}</b>
        {change && row.current != null ? <span className="text-muted"> ({row.current >= 0 ? 'build' : 'draw'})</span> : null}</p>
      <p className="text-muted">{year - 1}: {fmt(row.previous_year)}</p>
      <p className="text-muted">{window}-year average: {fmt(row.mean)} · min–max {fmt(row.min)} – {fmt(row.max)}</p>
      {quantiles ? <p className="text-muted">P10–P90 {fmt(row.p10)} – {fmt(row.p90)}</p> : null}
      {row.n < window ? <p className="text-amber">{row.n} of {window} comparison years; no band</p> : null}
    </div>
  )
}

/** JODI end-month closing stocks summed over one fixed set of countries (energy/inventories.py jodi_basket). */
function InternationalInventoriesPanel({ initial }: { initial: JodiBasket | null }) {
  const [view, setView] = useState<'level' | 'change'>('level')
  const [product, setProduct] = useState<JodiBasketProduct>(initial?.product ?? 'crude')
  const [window, setWindow] = useState(initial?.window ?? 5)
  const [end, setEnd] = useState<string | null>(null)
  const custom = !!initial && (product !== initial.product || window !== initial.window || end != null)
  const selected = useApi(signal => custom ? api.jodiBasket(product, window, end, signal) : Promise.resolve(null), [custom, product, window, end])
  const title = 'International Oil Inventories'
  if (!initial) return <Panel
    sources={['jodi']}
    id="international-inventories"
    title={title}
  >
    <p className="px-4 py-6 text-sm text-muted">The JODI basket is unavailable (energy catalog or Inventory Intelligence not reachable). See the data-quality notes below.</p>
    <div className="px-4 pb-3">
      <DataFreshness
        sources={[
          'gacc',
          'asian_oil',
          'jodi'
        ]}
        className="mb-1"
      />
      <ChinaCrudeBalance />
    </div>
  </Panel>
  const data = custom && selected.data?.product === product && selected.data.window === window && (end == null || selected.data.end === end) ? selected.data : custom ? null : initial
  const shown = data ?? initial
  const pick = (next: () => void) => {
    setEnd(null)
    next()
  }
  const aside = (
    <div className="flex flex-wrap items-center gap-2">
      <CompactSegmented variant="roomy" label="Inventory view" value={view} onChange={setView} options={[{ value: 'level', label: 'Level' }, { value: 'change', label: 'Change' }]} />
      <CompactSegmented variant="roomy"
        label="Product"
        value={product}
        onChange={value => pick(() => setProduct(value))}
        options={initial.products.map(p => ({
          value: p.id,
          label: p.id === 'crude' ? 'Crude' : p.id === 'products' ? 'Products' : 'Crude + products'
        }))}
      />
      <CompactSegmented variant="roomy"
        label="Seasonal window"
        value={window}
        onChange={value => pick(() => setWindow(value))}
        options={initial.windows.map(w => ({
          value: w,
          label: `${w}y`
        }))}
      />
      {shown.candidates.length ? (
        <label className="inline-flex items-center gap-1">
          <span className="sr-only">Basket end month</span>
          <select value={end ?? shown.end ?? ''} onChange={event => setEnd(event.target.value === shown.default_end ? null : event.target.value)}
            className="rounded-md border border-edge bg-panel px-2 py-1 font-mono text-[11px] text-foreground">
            {shown.candidates.map(c => <option
              key={c.end}
              value={c.end}
            >to {monthLabel(c.end)} · {c.countries} countries{c.end === shown.default_end ? ' (default)' : ''}</option>)}
          </select>
        </label>
      ) : null}
      {custom && selected.loading ? <span role="status">Loading…</span> : null}
    </div>
  )
  const body = () => {
    if (custom && selected.error) return <ErrorState message={selected.error} />
    if (!data) return <LoadingState label="Building the fixed-country basket…" />
    if (!data.available || !data.level || !data.change || !data.latest) {
      return (
        <div className="space-y-1 rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">
          <p className="font-semibold">Coverage warning: no basket can be shown for {data.label.toLowerCase()} over a {data.window}-year comparison.</p>
          {data.warnings.map(w => <p key={w}>{w}</p>)}
          {data.candidates.length ? <p className="text-muted">Countries with every month by end month: {data.candidates.map(c => `${c.end}: ${c.countries}`).join(' · ')}.</p> : null}
        </div>
      )
    }
    const latest = data.latest
    const year = data.year!, quantiles = !!data.quantiles
    const change = view === 'change'
    const rows = chartRows((change ? data.change : data.level).rows, quantiles)
    const lastLabel = MONTHS[Number(latest.period.slice(5, 7)) - 1]
    const yValue = change ? latest.change : latest.value
    const short = (change ? data.change : data.level).slots_without_full_history
    return (
      <>
        <p className="text-[11px] text-muted">
          <Chip label="Reported basket" tone="neutral" title="Fixed set of JODI reporting countries; not a world or regional total" />{' '}
          <b className="text-foreground">{data.countries.length} countries</b> reporting {data.label.toLowerCase()} closing stocks for every month {data.start} to {data.end} ·
          last observation <b className="font-mono text-foreground">
            {monthLabel(latest.period)}
          </b>: <b className="font-mono text-foreground">{grouped(latest.value)} million bbl</b>,{' '}
          {signed(latest.change, 1)} mb on the month ({latest.change >= 0 ? 'build' : 'draw'})
          {latest.deviation != null ? <>, {signed(latest.deviation, 0)} mb vs the {data.window}-year average</> : null}
          {latest.change_deviation != null ? <>, change {signed(latest.change_deviation, 1)} mb vs the seasonal norm</> : null}.
        </p>
        {data.end_reporting?.basket_share != null ? (
          <p className="text-[11px] text-muted">The basket holds {data.end_reporting.basket_share.toFixed(1)}% of the {data.label.toLowerCase()} stocks reported to JODI for {monthLabel(latest.period)} by {data.end_reporting.countries} countries. It is not all worldwide inventories: countries that do not report to JODI, or that miss any month, are outside it.</p>
        ) : null}
        {data.warnings.map(w => <p key={w} className="text-[11px] text-amber">{w}</p>)}
        <figure className="min-w-0">
          <figcaption className="mb-1 text-[10px] uppercase tracking-wider text-muted">
            {change ? `Monthly change · million bbl · above zero = build, below = draw · ${year} vs ${data.years![0]}–${data.years!.at(-1)}` : `End-month closing stocks · million bbl · ${year} vs ${data.years![0]}–${data.years!.at(-1)}`}
          </figcaption>
          <div className="h-72">
            <RowsChart
              rows={rows}
              height={'100%'}
              x={{ kind: 'category', value: 'label' }}
              formatAxis={{ left: value => (change ? signed(Number(value), 0) : grouped(Number(value))) }}
              domain={{ left: ['auto', 'auto'] }}
              legend={true}
              references={[...(change ? [{ value: 0, color: 'rgb(var(--color-muted))', label: '' }] : [])]}
              points={[
                {
                  at: lastLabel,
                  value: yValue,
                  radius: 4,
                  fill: STOCK_CURRENT,
                  stroke: 'rgb(var(--color-panel))',
                  width: 2,
                  label: `${monthLabel(latest.period)} · ${change ? `${signed(yValue, 1)}` : grouped(yValue)} mb`,
                },
              ]}
              series={[
                {
                  id: 'range',
                  value: 'range',
                  label: `${data.window}y min–max`,
                  kind: 'area' as const,
                  fill: '#64748b',
                  fillOpacity: 0.18,
                },
                ...(quantiles
                  ? [{ id: 'outer', value: 'outer', label: 'P10–P90', kind: 'area' as const, fill: '#64748b', fillOpacity: 0.2 }]
                  : []),
                {
                  id: 'mean',
                  value: 'mean',
                  label: `${data.window}y average`,
                  color: STOCK_NORM,
                  width: 1.5,
                  dash: parseChartDash('2 3'),
                },
                ...(change
                  ? [
                      {
                        id: 'current',
                        value: 'current',
                        label: `${year} change`,
                        kind: 'bar' as const,
                        color: STOCK_CURRENT,
                        maxBarWidth: 22,
                        bars: (r: (typeof rows)[number]) => ({ fill: (r.current ?? 0) >= 0 ? SURPLUS : DEFICIT }),
                      },
                    ]
                  : [
                      {
                        id: 'previous_year',
                        value: 'previous_year',
                        label: String(year - 1),
                        color: STOCK_PREVIOUS,
                        width: 2,
                        dash: parseChartDash('6 3'),
                      },
                      { id: 'current', value: 'current', label: String(year), color: STOCK_CURRENT, width: 2 },
                    ]),
              ]}
              tooltip={(row, _label, entries) => (
                <StockTooltip
                  change={change}
                  year={year}
                  window={data.window}
                  quantiles={quantiles}
                  active
                  payload={rowTooltipEntries(row, entries)}
                />
              )}
            />
          </div>
        </figure>
        {short ? <p className="text-[10px] text-muted">{short} months lack all {data.window} comparison years and show no band.</p> : null}
        <details className="text-[11px] text-muted">
          <summary className="cursor-pointer font-semibold text-accent-text">Basket countries ({data.countries.length})</summary>
          <ul className="mt-1 grid gap-x-4 gap-y-0.5 sm:grid-cols-2 lg:grid-cols-4">
            {data.countries.map(c => <li
              key={c.country}
              className="flex justify-between gap-2"
            >
              <span>{c.name} <span className="font-mono">
                {c.country}
              </span></span>
              <span className="font-mono text-subtle">
                {grouped(
                  c.latest,
                  1
                )}
              </span>
            </li>)}
          </ul>
          <p className="mt-1">Values: {monthLabel(latest.period)} closing stocks, million bbl.</p>
        </details>
        {data.excluded.length ? (
          <details className="text-[11px] text-muted">
            <summary className="cursor-pointer font-semibold text-accent-text">Excluded reporting countries ({data.excluded.length})</summary>
            <ul className="mt-1 space-y-0.5">
              {data.excluded.map(c => <li key={c.country}>{c.name} <span className="font-mono">
                {c.country}
              </span>: {c.reason}{c.first_missing ? ` (first gap ${c.first_missing})` : ''}</li>)}
            </ul>
          </details>
        ) : null}
      </>
    )
  }
  return (
    <Panel sources={['jodi']} id="international-inventories" title={title} aside={aside}>
      <div className="space-y-2 px-4 py-3">{body()}</div>
      <div className="px-4 pb-3"><DataFreshness sources={['gacc', 'asian_oil', 'jodi']} className="mb-1" /><ChinaCrudeBalance /></div>
      <p className="border-t border-edge px-4 py-2 text-[10px] text-muted">
        Source: <a
          href={shown.source_url}
          className="text-accent-text hover:underline"
          target="_blank"
          rel="noreferrer"
        >JODI Oil World Database</a>, {shown.codes.join(' + ')} / {shown.flow}, reported in thousand barrels, summed and shown in million barrels.
        {' '}{shown.scope} Membership is fixed for the whole comparison period: a country missing any month is left out, and nothing is filled in or counted as zero.
        {shown.product === 'combined' ? ' Crude + products adds CRUDEOIL and TOTPRODS, which are separate JODI categories; NGL and other primary oil are not included.' : ''}
        {' '}JODI data are revised; later releases can change past months. <Link
          to="/inventories"
          className="text-accent-text hover:underline"
        >Inventory Intelligence</Link> · <Link
          to="/jodi/overview"
          className="text-accent-text hover:underline"
        >JODI</Link>
      </p>
    </Panel>
  )
}

export function PulseInternationalInventoriesPanel() {
  const pulse = usePanelPulse()
  if (pulse.loading) return <PulsePending title="International Oil Inventories" id="international-inventories" error={null} />
  if (pulse.error) return <PulsePending title="International Oil Inventories" id="international-inventories" error={pulse.error} />
  return <InternationalInventoriesPanel initial={pulse.data?.internationalInventories ?? null} />
}
