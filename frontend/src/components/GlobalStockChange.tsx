import { CompactSegmented } from './Controls'
import { useState } from 'react'
import { RowsChart, parseChartDash, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { RANGES, STOCK_COLORS, STOCK_LABELS, baselineLabel, chartRows, cumulativeRows, formatSigned, type Range } from '../lib/globalStocks'
import type { GlobalStocks } from '../../shared/types/inventoryIntel'
import { DataFreshness } from './DataFreshness'
import { ErrorState, LoadingState } from './LoadingState'
import { monthLabel } from '../../shared/lib/format'

// World oil stock change, observed vs implied. Free-data counterpart of the observed
// inventories / oil on water charts built on licensed tanker data: the observed part is OECD only, and oil on water is
// never shown on its own, only inside the unobserved residual. Everything comes from /api/inventory-intel/global_stocks.

const BARS = ['us_commercial', 'us_spr', 'other_oecd', 'residual'] as const
type Mode = 'monthly' | 'cumulative'

function Swatch({ color, round }: { color: string; round?: boolean }) {
  return <span aria-hidden className={`mr-1 inline-block h-2 w-2 align-middle ${round ? 'rounded-full' : 'rounded-sm'}`} style={{ background: color }} />
}

function Summary({ data }: { data: GlobalStocks }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[34rem] text-[11px] tabular-nums">
        <caption className="sr-only">Cumulative stock change by period, million barrels</caption>
        <thead><tr className="text-left text-[10px] uppercase tracking-wider text-muted">
          <th className="px-2 py-1 font-semibold">Period (mb)</th>
          <th className="px-2 py-1 text-right font-semibold">World implied</th>
          <th className="px-2 py-1 text-right font-semibold">Observed OECD</th>
          <th className="px-2 py-1 text-right font-semibold">of which US comm. / SPR / other OECD</th>
          <th className="px-2 py-1 text-right font-semibold">Unobserved residual</th>
        </tr></thead>
        <tbody>{data.summary.map(s => (
          <tr key={s.label} className="border-t border-edge/60">
            <th
              scope="row"
              className="px-2 py-1 text-left font-normal text-subtle"
            >{s.label} <span className="text-muted">({s.start === s.end ? monthLabel(s.end) : `${monthLabel(s.start)} – ${monthLabel(s.end)}`})</span>
              {s.coverage.missing_world_months.length > 0 && (
                <span className="block text-amber">World total unavailable · missing {s.coverage.missing_world_months.map(monthLabel).join(', ')}</span>
              )}
              {s.coverage.missing_component_months.length > 0 && (
                <span className="block text-amber">Incomplete component coverage · {s.coverage.missing_component_months.map(monthLabel).join(', ')}</span>
              )}
            </th>
            <td
              className="px-2 py-1 text-right font-mono font-semibold text-foreground"
              title={`${formatSigned(
                s.mbd.world,
                2
              )} mb/d`}
            >
              {formatSigned(s.mb.world)}
            </td>
            <td className="px-2 py-1 text-right font-mono text-foreground" title={`${formatSigned(s.mbd.observed, 2)} mb/d`}>{formatSigned(s.mb.observed)}</td>
            <td className="px-2 py-1 text-right font-mono text-muted">{formatSigned(s.mb.us_commercial)} / {formatSigned(s.mb.us_spr)} / {formatSigned(s.mb.other_oecd)}</td>
            <td className="px-2 py-1 text-right font-mono text-subtle" title={`${formatSigned(s.mbd.residual, 2)} mb/d`}>{formatSigned(s.mb.residual)}</td>
          </tr>))}</tbody>
      </table>
    </div>
  )
}

function Chart({ data }: { data: GlobalStocks }) {
  const [mode, setMode] = useState<Mode>('monthly')
  const [range, setRange] = useState<Range>('3y')
  const [withForecast, setWithForecast] = useState(false)
  const rows = chartRows(data, range, withForecast)
  const cumulative = cumulativeRows(rows)
  const firstForecast = rows.find(r => r.forecast)?.label
  const fmt = (v: unknown, name: unknown) => [typeof v === 'number' ? `${formatSigned(v, 1)} mb` : '—', String(name)] as [string, string]
  const formatLabel = (_: unknown, p: ReadonlyArray<{ payload?: { period: string; forecast: boolean } }> | undefined) => {
    const r = p?.[0]?.payload
    return r ? `${monthLabel(r.period)}${r.forecast ? ' · STEO estimate / forecast' : ''}` : ''
  }
  return (
    <figure className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <CompactSegmented variant="flush" label="Chart mode" value={mode} onChange={setMode} options={[['monthly', 'Monthly change'], ['cumulative', 'Cumulative']]} />
        <CompactSegmented variant="flush"
          label="Range"
          value={range}
          onChange={setRange}
          options={(Object.keys(RANGES) as Range[]).map(r => [
            r,
            r === 'all' ? `All (${data.coverage.first_period?.slice(
              0,
              4
            )}–)` : r.toUpperCase()
          ])}
        />
        <label className="inline-flex items-center gap-1 text-[11px] text-muted">
          <input
            type="checkbox"
            checked={withForecast}
            onChange={e => setWithForecast(e.target.checked)}
          /> STEO forecast to {data.coverage.forecast_through ? monthLabel(data.coverage.forecast_through) : '—'}
        </label>
      </div>
      <figcaption className="text-[11px] font-semibold text-foreground">
        {mode === 'monthly' ? 'Monthly stock change, million barrels (build +, draw −)' : `Cumulative stock change since ${baselineLabel(rows)}, million barrels: a change, not a stock level`}
        {withForecast ? <span className="font-normal text-muted"> · {mode === 'monthly' ? 'faded months' : 'months after the dashed line'} are STEO estimates / forecasts, not observations</span> : null}
      </figcaption>
      {mode === 'cumulative' && rows.some(r => r.world === null || (!r.forecast && r.observed === null)) && (
        <p className="text-[11px] text-muted">Each cumulative series stops at its first missing month.</p>
      )}
      <div className="h-72">
        <>{mode === 'monthly' ? (
            <RowsChart
              rows={rows}
              height={'100%'}
              x={{ kind: 'category', value: 'label' }}
              legend={false}
              references={[{ value: 0, color: 'rgb(var(--color-muted))', opacity: 0.6, label: '' }]}
              vertical={[
                ...(firstForecast
                  ? [{ at: firstForecast, color: 'rgb(var(--color-muted))', dash: parseChartDash('3 3'), label: 'forecast' }]
                  : []),
              ]}
              series={[
                ...BARS.map(k => ({
                  id: k,
                  value: k,
                  label: STOCK_LABELS[k],
                  kind: 'bar' as const,
                  color: STOCK_COLORS[k],
                  stack: String('s'),
                  bars: (r: (typeof rows)[number]) => ({ opacity: r.forecast ? 0.35 : k === 'residual' ? 0.7 : 1 }),
                })),
                {
                  id: 'world',
                  value: 'world',
                  label: STOCK_LABELS.world,
                  color: STOCK_COLORS.world,
                  width: 1.5,
                  dots: {
                    radius: 1.5,
                    fill: STOCK_COLORS.world,
                    width: 0,
                  },
                },
              ]}
              tooltip={(row, label, entries) => (
                <ChartRowTooltip row={row} label={label} entries={entries} format={fmt} formatLabel={formatLabel} />
              )}
            />
          ) : (
            <RowsChart
              rows={cumulative}
              height={'100%'}
              x={{ kind: 'category', value: 'label' }}
              legend={false}
              references={[{ value: 0, color: 'rgb(var(--color-muted))', opacity: 0.6, label: '' }]}
              vertical={[
                ...(firstForecast
                  ? [{ at: firstForecast, color: 'rgb(var(--color-muted))', dash: parseChartDash('3 3'), label: 'forecast' }]
                  : []),
              ]}
              series={[
                { id: 'world', value: 'world', label: STOCK_LABELS.world, color: STOCK_COLORS.world, width: 2 },
                { id: 'observed', value: 'observed', label: STOCK_LABELS.observed, color: STOCK_COLORS.observed, width: 2 },
                {
                  id: 'residual',
                  value: 'residual',
                  label: STOCK_LABELS.residual,
                  color: STOCK_COLORS.residual,
                  width: 1.5,
                  dash: parseChartDash('4 3'),
                },
              ]}
              tooltip={(row, label, entries) => (
                <ChartRowTooltip row={row} label={label} entries={entries} format={fmt} formatLabel={formatLabel} />
              )}
            />
          )}</>
      </div>
      <p className="text-[10px] leading-4 text-muted">
        {mode === 'monthly' ? <>
          {BARS.map(k => <span key={k} className="mr-2 inline-block"><Swatch color={STOCK_COLORS[k]} />{STOCK_LABELS[k]}</span>)}
          <span className="inline-block"><Swatch color={STOCK_COLORS.world} round />{STOCK_LABELS.world}</span>
        </> : <>
          <span className="mr-2 inline-block"><Swatch color={STOCK_COLORS.world} round />{STOCK_LABELS.world}</span>
          <span className="mr-2 inline-block"><Swatch
            color={STOCK_COLORS.observed}
            round
          />{STOCK_LABELS.observed} (US commercial + SPR + other OECD commercial)</span>
          <span className="inline-block"><Swatch color={STOCK_COLORS.residual} round />{STOCK_LABELS.residual}</span>
        </>}
      </p>
    </figure>
  )
}

export function GlobalStockChangeBody({ data }: { data: GlobalStocks }) {
  const s = data.source
  const level = data.oecd_level
  return (
    <div className="space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-2 text-[10px] font-bold uppercase tracking-wide">
        <span className="rounded border border-accent/40 bg-accent/5 px-1.5 py-0.5 text-accent-text">Crude oil and other liquids</span>
        <span className="rounded border border-edge px-1.5 py-0.5 text-muted">Monthly · {monthLabel(data.coverage.first_period!)} – {monthLabel(data.coverage.last_period!)}</span>
        <span className="rounded border border-edge px-1.5 py-0.5 text-muted">Million barrels (mb/d × days)</span>
        <span className="rounded border border-amber/40 bg-amber/5 px-1.5 py-0.5 text-amber">Observed: OECD only · world total is implied</span>
      </div>
      {data.reading ? (
        <div className="rounded border border-accent/30 bg-accent/5 px-3 py-2">
          <p className="text-[12px] font-semibold text-foreground">{data.reading.headline}</p>
          <p className="text-[11px] text-subtle">{data.reading.text}</p>
          {data.reading.caveat ? <p className="mt-0.5 text-[11px] text-amber">{data.reading.caveat}</p> : null}
        </div>
      ) : null}
      <Chart data={data} />
      <Summary data={data} />
      <DataFreshness sources={['steo']} dataThrough={data.coverage.last_period ?? undefined} />
      <div className="space-y-1 text-[10px] leading-4 text-muted">
        <p><span className="font-semibold text-subtle">Source.</span> {s.name}, release {s.newest_release} (published {s.released}){s.url ? <> · <a
          className="text-accent-text hover:underline"
          href={s.url}
        >workbook ↗</a></> : null}. Each month comes from the newest release that still reports it as history ({s.releases_used} releases used, first usable {s.first_accepted_release}); forecast months come only from release {s.newest_release}. The latest one or two “historical” months are EIA estimates and are revised in later releases.</p>
        <p><span className="font-semibold text-subtle">What is observed.</span> US commercial stocks and the SPR (EIA), and other OECD commercial stocks as reported by STEO, all crude plus products and other liquids.{level?.status === 'historical' ? ` Observed OECD commercial stocks stood at ${level.oecd_commercial_mb.toLocaleString('en-US')} mb at end ${monthLabel(level.period)}.` : ''} SPR = STEO US stock change minus the US commercial level change; it matches EIA weekly SPR month-end changes to within week-timing differences.</p>
        <p><span className="font-semibold text-subtle">Unobserved residual.</span> The grey bar is EIA's “other inventory draws and balance”: world supply minus consumption less the observed OECD
          change. It is a calculated remainder, not a measured inventory. It may reflect non-OECD stock changes
          (including China), oil on water (in transit and floating storage), OECD government stocks outside the US, or
          supply/demand measurement error, and these cannot be separated. Oil on water is therefore never shown
          separately or added on top, so nothing is double counted. A large grey bar means the implied change is not confirmed by observed stocks.</p>
        <p><span className="font-semibold text-subtle">Not available from free data.</span> A measured world inventory level, oil on water, floating storage and non-OECD stock levels: the IEA publishes these
          only in its subscription Oil Market Report (from licensed Kpler/Kayrros data); EIA does not publish them.
          JODI country stocks are not summed into a world figure (China reports no stocks; coverage and definitions vary).</p>
        <p><span className="font-semibold text-subtle">Checks.</span> For months with the required data, the US, other OECD and residual rows must add up to the world row and
          other OECD must equal the change in the published other-OECD commercial level. {s.excluded_releases} older releases fail these checks or report these rows in other units, and are not used; before November 2019 “Other OECD” included government stocks.</p>
      </div>
    </div>
  )
}

/** World stock change from EIA STEO: observed OECD components vs the unobserved residual. */
export function GlobalStockChange({ asOf }: { asOf: string | null }) {
  const result = useApi(signal => api.globalStocks(asOf, signal), [asOf])
  return (
    <section id="global-stock-change" className="min-w-0 rounded-xl border border-edge bg-panel">
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-edge px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">World oil stocks: building or drawing?</h2>
        <span className="text-[11px] text-muted">EIA STEO table 3a · observed OECD vs unobserved remainder · monthly</span>
      </div>
      {result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
        : !result.data ? <LoadingState label="Splitting the world stock change into observed and unobserved parts…" /> : <GlobalStockChangeBody data={result.data} />}
    </section>
  )
}
