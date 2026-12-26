import { Fragment, useState } from 'react'
import { Link } from 'react-router-dom'
import { ErrorState, LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { SegmentedControl } from '../../components/Controls.tsx'
import { TimeSeriesChart } from '../../components/TimeSeriesChart.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { newYorkTime } from '../../lib/events.ts'
import { mean } from '../../../shared/lib/stats.ts'
import { EventDetail, UpcomingCard } from '../../pages/EventsPage.tsx'
import type { EventList } from '../../../shared/types/events.ts'
import type { GasReport } from '../../../shared/types/naturalGas.ts'
import { fetchJson } from '../../lib/http.ts'

const cell = 'px-2 py-2 tabular-nums'
const number = (value: number | null | undefined, places = 0, signed = true) => value == null ? '—' :
  value.toLocaleString('en-US', { minimumFractionDigits: places, maximumFractionDigits: places, signDisplay: signed ? 'exceptZero' : 'auto' })

async function get<T>(path: string, signal: AbortSignal): Promise<T> {
  return fetchJson(path, { signal, cache: 'no-store', failure: 'Could not load the storage reports' })
}

function Upcoming() {
  const [revision, setRevision] = useState(0)
  const { data, error, loading } = useApi(signal => get<EventList>('/api/events/upcoming?type=eia_wngsr&limit=1', signal), [], { refreshKey: revision })
  const next = data?.events[0]
  return <section className="space-y-2 rounded-xl border border-edge bg-panel p-4">
    <h2 className="font-semibold">Next storage release</h2>
    {error ? <p className="text-sm text-muted">{error}</p> : next ?
      <UpcomingCard key={next.id} event={next} onChange={() => setRevision(value => value + 1)} /> :
      loading ? <LoadingState compact label="Loading the release calendar…" /> :
      <p className="text-sm text-muted">The next release has not been scheduled in the dashboard.</p>}
    <p className="text-xs text-muted">Enter a sourced estimate of the reported stock change before release. <a
      className="text-accent-text"
      href="https://ir.eia.gov/ngs/schedule.html"
    >EIA release schedule</a></p>
  </section>
}

export default function NaturalGasStorageReportsPage() {
  const { data, loading, error } = useApi(signal => get<GasReport>('/api/commodities/natural-gas/storage-reports', signal))
  const [span, setSpan] = useState('52')
  const [detail, setDetail] = useState<string | null>(null)
  const rows = data?.rows.slice(0, span === 'All' ? undefined : Number(span)) ?? []
  const chart = [...rows].reverse().map(({ event, seasonalChange }) => ({
    date: event.reference_period, actual: event.metrics[0]?.actual ?? null, seasonalChange
  }))
  const baselineGroups = [{ label: 'Below seasonal', wanted: -1 }, { label: 'Above seasonal', wanted: 1 }]
  return <div className="space-y-4">
    <PageHeader
      eyebrow="Natural gas"
      title="EIA storage reports"
      subtitle="Weekly Lower 48 storage changes, recorded expectations and NYMEX Henry Hub futures moves."
    />
    <Upcoming />
    <section className="space-y-3 rounded-xl border border-edge bg-panel p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">Release history</h2>
        <SegmentedControl label="Storage report history" value={span} options={[
          { value: '26', label: '26 weeks' }, { value: '52', label: '52 weeks' }, { value: 'All', label: 'All' }
        ]} onChange={setSpan} />
      </div>
      {loading ? <LoadingState compact label="Loading storage history…" /> : error ? <ErrorState message={error} /> :
        !rows.length ? <p className="text-sm text-muted">Storage releases have yet to be collected.</p> : <>
          <TimeSeriesChart data={chart} series={[
            { key: 'actual', name: 'Weekly stock change', color: '#4cc9f0', type: 'bar' },
            { key: 'seasonalChange', name: 'Derived five-year seasonal change', color: '#f5b942' }
          ]} unit="Bcf" height={290} zeroLine />
          {data?.priceError && <p className="text-sm text-muted">{data.priceError}</p>}
          {(!data?.storageThrough || data.storageThrough < rows[0].event.reference_period) &&
            <p className="text-xs text-muted">Seasonal comparisons {data?.storageThrough ? `available through ${data.storageThrough}` : 'are awaiting a storage history refresh'}.</p>}
          <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted">
            {baselineGroups.map(({ label, wanted }) => {
              const moves = rows.flatMap(({ event, seasonalChange, moves }) => seasonalChange != null && moves?.closeChange != null &&
                Math.sign((event.metrics[0]?.actual ?? seasonalChange) - seasonalChange) === wanted ? [moves.closeChange] : [])
              return <span key={label}>{label} · mean session move {moves.length >= 5 ? number(mean(moves), 3) : '—'} USD/MMBtu · {moves.length} reports</span>
            })}
          </div>
          <div className="max-h-[36rem] overflow-auto">
            <table className="w-full whitespace-nowrap text-left text-xs" aria-label="Natural gas storage report and futures reaction history">
              <thead className="sticky top-0 bg-panel text-muted">
                <tr>
                  {[
                    'Week ending',
                    'Scheduled (ET)',
                    'Stocks Bcf',
                    'Change Bcf',
                    'Δ vs seasonal Bcf',
                    'Consensus Bcf',
                    'Surprise Bcf',
                    'NG +15m USD/MMBtu',
                    'NG session Δ USD/MMBtu'
                  ].map(label =>
                <th scope="col" className={cell} key={label}>{label}</th>)}
                </tr>
              </thead>
              <tbody>{rows.map(({ event, seasonalChange, stockDeviation, moves }) => {
                const metric = event.metrics[0]
                const open = detail === event.id
                return <Fragment key={event.id}>
                  <tr className="border-t border-edge">
                    <th
                      scope="row"
                      className={cell}
                    >
                      <button
                        type="button"
                        className="text-accent-text hover:underline"
                        aria-expanded={open}
                        onClick={() => setDetail(open ? null : event.id)}
                      >
                        {event.reference_period}
                      </button>
                    </th>
                    <td className={cell}>{newYorkTime(event.scheduled_at)}</td>
                    <td
                      className={cell}
                      title={stockDeviation == null ? undefined : `${number(stockDeviation)} Bcf vs five-year stock level`}
                    >
                      {number(
                        metric.actual_level,
                        0,
                        false
                      )}
                      {stockDeviation != null && <span className="ml-1 text-muted">({number(stockDeviation)} vs 5y)</span>}
                    </td>
                    <td className={cell}>
                      {number(metric.actual)}
                      {metric.actual_quality === 'current_vintage' && <sup
                        className="ml-0.5 text-muted"
                        title="Backfilled from revised history"
                      >*</sup>}
                    </td>
                    <td className={cell}>{number(seasonalChange == null || metric.actual == null ? null : metric.actual - seasonalChange)}</td>
                    <td
                      className={cell}
                      title={metric.expected_source ?? undefined}
                    >
                      {number(metric.expected)}
                      {metric.expected_quality === 'backfilled' && <sup
                        className="ml-0.5 text-muted"
                        title="Consensus backfilled after release"
                      >†</sup>}
                    </td>
                    <td className={cell}>{number(metric.surprise_abs)}</td>
                    <td className={cell} title={moves?.intradayContract ?? undefined}>{number(moves?.change15m, 3)}</td>
                    <td className={cell} title={moves?.dailyContract ?? undefined}>{number(moves?.closeChange, 3)}</td>
                  </tr>
                  {open && <tr><td className="whitespace-normal p-3" colSpan={9}><EventDetail id={event.id} /></td></tr>}
                </Fragment>
              })}</tbody>
            </table>
          </div>
          <p className="text-xs text-muted">Stock changes use consecutive published stock levels. The seasonal reference uses comparable Fridays in the previous
            five years. A surprise requires a recorded consensus. * Revised history. † Consensus backfilled after release.</p>
          <p className="text-xs text-muted">The 15-minute move compares the immediately preceding and following bar closes at EIA’s scheduled time. The session
            move compares two daily closes of the same contract and includes trading outside the release window.</p>
        </>}
      <p className="text-sm"><Link
        className="text-accent-text"
        to="/eia/gas-storage"
      >Storage levels and seasonality</Link> · <Link
        className="text-accent-text"
        to="/energy/weather"
      >Storage and weather</Link> · <Link
        className="text-accent-text"
        to="/commodities/natural-gas/balance"
      >U.S. supply and demand</Link></p>
    </section>
  </div>
}
