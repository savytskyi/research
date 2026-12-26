import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { seriesMetadata } from '../../shared/config/seriesMetadata'
import { currentStats } from '../../shared/lib/stats'
import { changeUnit, formatValue, ordinalPercentile } from '../../shared/lib/format'
import { describeSeries } from '../lib/signals'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { AssessmentBadge, MovementBadge } from '../components/SignalBadge'
import { Freshness } from '../components/Freshness'

const datasets = [
  ['us_commercial_crude_stocks_weekly', '/eia/crude-stocks'],
  ['cushing_crude_stocks_weekly', '/eia/cushing'],
  ['us_crude_production_weekly', '/eia/production'],
  ['us_refiner_crude_inputs_weekly', '/eia/refinery-inputs'],
  ['us_gasoline_stocks_weekly', '/eia/gasoline'],
  ['us_gasoline_product_supplied_weekly', '/eia/gasoline-demand'],
  ['us_distillate_stocks_weekly', '/eia/distillates'],
  ['us_jetfuel_product_supplied_weekly', '/eia/jet-fuel']
] as const

function EiaOverviewCard({ id, route }: { id: typeof datasets[number][0]; route: string }) {
  const [attempt, setAttempt] = useState(0)
  const { data: response, loading, error } = useApi(signal => api.eia(id, signal), [id, attempt])
  const definition = seriesMetadata[id]
  if (loading) return <LoadingState compact label={`Loading ${definition.name}…`} />
  if (error || !response) return <section className="space-y-2 rounded-xl border border-edge bg-panel p-4">
    <h2 className="text-sm font-semibold"><Link to={route}>{definition.name}</Link></h2>
    <ErrorState message="This EIA series is temporarily unavailable." hint={null} />
    <button type="button" className="text-sm text-accent-text hover:underline"
      onClick={() => setAttempt(value => value + 1)}>Retry</button>
  </section>
  const stats = currentStats(response.points)
  const signal = describeSeries(response.points, definition)
  return (
    <Link to={route} className="rounded-xl border border-edge bg-panel p-4 shadow-panel transition hover:border-line">
      <div className="flex items-start justify-between gap-2">
        <div>
          <p className="font-mono text-[9px] text-muted">
            {definition.sourceCode}
          </p>
          <h2 className="mt-1 text-sm font-semibold">
            {definition.name}
          </h2>
        </div>
        <div className="flex flex-col items-end gap-1">
          <MovementBadge description={signal} />
          <AssessmentBadge sourceSeriesId={definition.sourceCode} />
        </div>
      </div>
      <p className="mt-5 font-mono text-xl font-semibold">{formatValue(stats?.value, definition.unit)}</p>
      <div className="mt-3 flex gap-4 border-t border-edge pt-3 text-xs text-muted">
        <span>WoW <strong className="font-mono text-subtle">
          {formatValue(
            stats?.change,
            changeUnit(definition.unit),
            true
          )}
        </strong></span>
        <span>5Y <strong className="text-subtle">
          {ordinalPercentile(stats?.percentile5y)}
        </strong></span>
      </div>
      {stats ? <div className="mt-3"><Freshness meta={response.meta} observationDate={stats.date} /></div> : null}
    </Link>
  )
}

export function EiaOverviewPage() {
  return (
    <div className="space-y-5">
      <PageHeader
        eyebrow="EIA · Weekly petroleum"
        title="EIA Overview"
        subtitle="A compact gateway to the primary U.S. inventory, supply, refinery, and product-demand charts."
      />
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
        {datasets.map(([id, route]) => <EiaOverviewCard key={id} id={id} route={route} />)}
      </div>
      <Link
        to="/eia/supply-demand"
        className="block rounded-xl border border-accent/20 bg-accent/5 p-5 hover:border-accent/40"
      >
        <p className="text-sm font-semibold text-accent-text">Open the Simple U.S. crude flow proxy →</p>
        <p className="mt-1 text-xs leading-5 text-muted">Compare production + imports − refinery inputs − exports with actual weekly commercial crude stock changes.</p>
      </Link>
    </div>
  )
}
