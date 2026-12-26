import { CALL_COLOR, fmtShare, inStrikeWindow, PUT_COLOR, type StrikeWindow } from '../../lib/optionsFlow'
import { fmtFutures, optionExpiryLabel } from '../../lib/optionsGamma'
import type { DealerDeltaSensitivity, DealerScenarioId, DeltaSensitivityCoverage, GammaDealerScenariosResponse } from '../../../shared/types/optionsGamma'
import { StrikeChart, type StrikeSeries } from './OptionsShared'
import { PanelNote } from './gamma/GammaShared'

type Rate = NonNullable<GammaDealerScenariosResponse['rate']>

export function ScenarioStat({ label, value, detail, tone }: { label: React.ReactNode; value: React.ReactNode; detail?: React.ReactNode; tone?: string }) {
  return <div className="min-w-0 rounded-lg border border-edge px-3 py-2">
    <dt className="flex items-center text-[10px] font-semibold uppercase tracking-[0.14em] text-muted">{label}</dt>
    <dd className={`mt-0.5 font-mono text-sm font-semibold ${tone ?? 'text-foreground'}`}>{value}</dd>
    {detail ? <dd className="mt-0.5 text-[10px] text-muted">{detail}</dd> : null}
  </div>
}

const NET_COLOR = '#e2e8f0'
const DELTA_SERIES: StrikeSeries[] = [
  { key: 'iv_delta_change', name: 'IV only', color: CALL_COLOR, format: fmtFutures },
  { key: 'time_delta_change', name: 'Time only', color: PUT_COLOR, format: fmtFutures },
  { key: 'combined_delta_change', name: 'Combined', color: NET_COLOR, kind: 'line', format: fmtFutures }
]

export function DeltaSensitivity({ coverage, sensitivity, choice, price, unit, model, rate, window }: {
  coverage: DeltaSensitivityCoverage; sensitivity: DealerDeltaSensitivity; choice: DealerScenarioId
  price: number | null; unit: string; model: string; rate?: Rate; window?: StrikeWindow
}) {
  const format = (value: number | null) => unit === 'futures contracts'
    ? fmtFutures(value) : value == null ? '—' : value.toLocaleString('en-US', { maximumFractionDigits: 2 })
  const series = DELTA_SERIES.map(item => ({ ...item, format }))
  const { total, expiries, strikes } = sensitivity
  const rows = window ? inStrikeWindow(strikes, price, window) : strikes
  return <>
    <PanelNote>Scenario {choice} · {coverage.iv_shift > 0 ? '+' : ''}{coverage.iv_shift} vol points · {coverage.elapsed_days} elapsed days · fixed underlying price · {unit}</PanelNote>
    <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
      <ScenarioStat label="Vanna" value={format(total.vanna)} detail="Inventory delta per +1 vol point" />
      <ScenarioStat label="Charm" value={format(total.charm)} detail="Inventory delta per elapsed day" />
      <ScenarioStat label="Combined delta change" value={format(total.combined_delta_change)}
        detail={`IV ${format(total.iv_delta_change)} · time ${format(total.time_delta_change)} · interaction ${format(total.interaction_delta_change)}`} />
      <ScenarioStat label="Neutralizing hedge" value={format(total.hedge_futures)} detail="Opposite of combined inventory delta" />
    </dl>
    <StrikeChart rows={rows} series={series} futurePrice={price} height={240}
      extras={[
        { key: 'vanna', name: 'Vanna per vol point', format },
        { key: 'charm', name: 'Charm per elapsed day', format },
        { key: 'hedge_futures', name: 'Neutralizing hedge', format }
      ]}
      yFormat={value => format(value).replace(' fut', '')} />
    <details className="text-xs text-muted">
      <summary className="cursor-pointer">Contributions by expiry</summary>
      <div className="mt-1 overflow-x-auto">
        <table className="w-full text-right">
          <thead>
            <tr>{['Expiry / class', 'Vanna / pt', 'Charm / day', 'IV only', 'Time only', 'Combined', 'Hedge'].map(label =>
              <th key={label} scope="col" className="p-1.5 first:text-left">{label}</th>)}</tr>
          </thead>
          <tbody>{expiries.map(item => <tr key={item.expiry_id} className="border-t border-edge font-mono text-foreground">
            <th scope="row" className="p-1.5 text-left font-normal">{optionExpiryLabel(item)}</th>
            {[item.vanna, item.charm, item.iv_delta_change, item.time_delta_change, item.combined_delta_change, item.hedge_futures]
              .map((value, i) => <td key={i} className="p-1.5">{format(value)}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
    </details>
    <PanelNote>
      {coverage.rows_used.toLocaleString()} priced rows
      {coverage.total_known_oi ? ` · ${fmtShare(coverage.known_oi / coverage.total_known_oi)} of known OI` : ' · observed OI totals zero'}
      {coverage.rows_reaching_expiry > 0 ? ` · ${coverage.rows_reaching_expiry} rows reach expiry` : ''}
      {coverage.rows_iv_floored > 0 ? ` · ${coverage.rows_iv_floored} live rows hit the IV floor` : ''}
    </PanelNote>
    <details className="text-[11px] text-muted">
      <summary className="cursor-pointer">Pricing and coverage</summary>
      <p className="mt-1">{model} at fixed underlying price and rate. Time uses ACT/365 to {coverage.expiry_cutoff.time} ({coverage.expiry_cutoff.timezone}).
        Rates: {rate ? `${(100 * rate.rate).toFixed(2)}% (${rate.source}${rate.fallback ? ', fallback' : ''})` : 'unavailable'}.
        At expiry the model uses payoff delta. Downward shocks floor IV at 1% or the base IV, whichever is lower.
        Open interest is reported per contract and can reflect a prior session. A and B assume opposing sides of the reported OI.</p>
      {Object.entries(coverage.excluded).map(([reason, excluded]) =>
        <p key={reason}>{excluded.rows} excluded · {reason.replaceAll('_', ' ')}</p>)}
    </details>
  </>
}
