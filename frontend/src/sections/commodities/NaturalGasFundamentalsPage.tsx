import { GfsForecastPanel } from '../../components/GfsForecast'
import { FundamentalsIndicators } from '../../components/FundamentalsIndicators'
import { ErrorState, LoadingState } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { useApi } from '../../hooks/useApi'
import { api } from '../../lib/api'

export default function NaturalGasFundamentalsPage() {
  const { data, loading, error } = useApi(api.naturalGasFundamentals)
  const weather = data?.indicators.find(row => row.key === 'gfs_7d')?.current
  const storage = data?.indicators.find(row => row.key === 'storage')?.current

  return <div className="space-y-4">
    <PageHeader eyebrow="Natural gas" title="Natural Gas Fundamentals Score"
      subtitle="U.S. physical fundamentals, NOAA weather demand, STEO outlook, and Henry Hub market readings." />
    {loading && <LoadingState label="Loading the natural gas fundamentals score…" />}
    {error && <ErrorState message={error} />}
    {data && <section className="space-y-4 rounded-xl border border-edge bg-panel p-5 shadow-panel">
      <div className="flex flex-wrap items-end gap-x-8 gap-y-2">
        <div>
          <h2 className="text-sm font-medium text-muted">Lower 48 storage tightness</h2>
          <p className="text-2xl font-semibold tabular-nums text-foreground">
            {storage?.score == null ? 'Unavailable' : `${storage.score.toFixed(1)} / 100`}
          </p>
        </div>
        <div>
          <h2 className="text-sm font-medium text-muted">7-day weather demand</h2>
          <p className="text-2xl font-semibold tabular-nums text-foreground">
            {weather?.score == null ? 'Unavailable' : `${weather.score.toFixed(1)} / 100`}
          </p>
        </div>
        <p className="text-xs text-muted">{storage ? `Week ended ${storage.date} · ` : ''}Dashboard as of {data.as_of}</p>
      </div>
      {data.incomplete_storage.length > 0 && <p className="text-sm text-muted">
        Weekly storage coverage is incomplete. Previous published readings remain where available for {data.incomplete_storage.join(', ')}.
      </p>}
      <details className="rounded-lg border border-edge px-3 py-2 text-xs text-muted">
        <summary className="cursor-pointer font-semibold text-foreground">Methodology and data coverage</summary>
        <div className="mt-2 max-w-4xl space-y-2">
          <p>Each score is independent. Impact equals score minus 50. Higher physical and STEO scores indicate tighter fundamentals.
            Higher weather scores indicate greater forecast heating or cooling demand relative to seasonal normals. Higher market scores indicate more backwardation or more long exposure. Select an indicator to see its calculation and coverage.</p>
          <p>Regional storage and injection pace explain national storage. The sector and trade rows show the inputs to their respective aggregates.
            Gas-fired generation is a timely proxy for power demand alongside monthly power-sector gas use. Context rows carry no score impact.</p>
          <p>The weather score stands on its own alongside observed gas consumption and the STEO balance.
            The 14-day window and consecutive-cycle revisions provide context for the 7-day score. The source is a single deterministic GFS forecast.
            Historical charts cover up to 365 days of eligible NOAA cycles. The current score expires 24 hours after initialization.</p>
          <p>Most observation histories use the latest retained EIA, CFTC and IBKR data and can change with revisions. The at-release storage comparison uses dated EIA WNGSR evidence.
            STEO history uses verified archive editions, eligible the next New York calendar day. Missing inputs leave gaps.</p>
          <p>Methodology {data.methodology}</p>
        </div>
      </details>
      <FundamentalsIndicators data={data} gas />
    </section>}
    <GfsForecastPanel />
  </div>
}
