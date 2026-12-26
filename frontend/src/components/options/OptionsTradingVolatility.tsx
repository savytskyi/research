import { isUnavailable, useOptions } from '../../hooks/useOptions'
import { fmtIv, fmtQuote, fmtVolPoints, isoDay, utcMinute } from '../../lib/optionsFlow'
import { expectedRange } from '../../lib/optionsTrading'
import { ErrorState, LoadingState } from '../LoadingState'
import { TimeSeriesChart } from '../TimeSeriesChart'
import { useOptionsFlow } from './OptionsFlowContext'
import { Panel } from './OptionsShared'
import { percent } from '../../lib/numbers'


export function SelectedExpiryVolatility() {
  const { base, priceUnit } = useOptionsFlow()
  const smile = useOptions('smile', base ? { ...base, compare: ',' } : null)
  const rv = useOptions('trading-rv', base)
  if (!base) return null
  const data = smile.data && !isUnavailable(smile.data) ? smile.data : null
  const series = data?.series[0]
  const capture = series?.snapshot
  const realized = rv.data?.status === 'ok' && rv.data.captured_at === capture?.captured_at ? rv.data.realized : null
  const days = data && capture ? (Date.parse(isoDay(data.expiry.expiry)) - Date.parse(capture.trading_date)) / 86_400_000 : 0
  const iv = series?.atm_iv ?? null
  const range = expectedRange(series?.future_price, iv, days)
  const windows = [5, 10, 20, 60]
  const horizon = days * 252 / 365
  const closest = days > 0 ? windows.reduce((a, b) => Math.abs(a - horizon) <= Math.abs(b - horizon) ? a : b) : null

  return <Panel title="Selected Expiry · IV and Realized Volatility" subtitle={data && capture
    ? `${data.expiry.future} · ${isoDay(data.expiry.expiry)} · ${days} calendar DTE at capture · ${utcMinute(capture.captured_at)} UTC` : undefined}>
    {smile.error ? <ErrorState message={smile.error} /> : smile.loading ? <LoadingState label="Loading expiry volatility…" />
      : !capture ? <p className="text-sm text-muted">No usable capture for this expiry.</p> : <>
        <dl className="grid gap-3 text-sm sm:grid-cols-2">
          <div><dt className="text-muted">ATM IV</dt><dd className="font-mono">{fmtIv(iv)}</dd></div>
          <div><dt className="text-muted">Estimated 1σ range at expiry ({priceUnit})</dt>
            <dd className="font-mono">{range ? range.map(fmtQuote).join(' to ') : '—'}</dd></div>
        </dl>
        <p className="text-xs text-muted">Range uses the captured futures price ± price × annualized IV × √(calendar DTE / 365). It is a model estimate of move
          size. It carries no historical coverage or trade probability.</p>
        {rv.error ? <ErrorState message={rv.error} /> : rv.loading ? <LoadingState label="Loading same-contract realized volatility…" />
          : <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {windows.map(window => {
              const value = realized?.[`rv${window}`]
              return <div key={window}>
                <dt className="text-xs text-muted">RV{window}{window === closest ? ' · closest horizon' : ''}</dt>
                <dd className="font-mono">{percent(value?.value ?? null)}</dd>
                <dd className="text-xs text-muted">{value?.value != null && iv != null ? `IV − RV ${fmtVolPoints(iv * 100 - value.value)}`
                  : value?.status.replaceAll('_', ' ') ?? 'Unavailable'}</dd>
              </div>
            })}
          </dl>}
        <p className="text-xs text-muted">RV uses consecutive daily IBKR trade-bar closes for this exact futures contract, through the session before capture.
          The closest horizon uses calendar DTE × 252/365.</p>
      </>}
  </Panel>
}

export function MarketIvHistory() {
  const { symbol, filters } = useOptionsFlow()
  const query = useOptions('trading-volatility', { symbol, as_of: filters.asOf })
  const data = query.data?.status === 'ok' ? query.data : null
  return <Panel
    title="30-Day ATM IV History"
    subtitle="One daily value from the latest usable capture. Listed expiries must bracket 30 days for total-variance interpolation."
  >
    {query.error ? <ErrorState message={query.error} /> : query.loading ? <LoadingState label="Loading IV history…" />
      : !data ? <p className="text-sm text-muted">No captured IV history for this product and date.</p> : <>
        <dl className="grid grid-cols-3 gap-3">
          {[
            ['30-day IV', percent(data.rank.current)], ['IV rank', percent(data.rank.rank)], ['IV percentile', percent(data.rank.percentile)]
          ].map(([label, value]) => <div key={label}><dt className="text-xs text-muted">{label}</dt><dd className="font-mono">{value}</dd></div>)}
        </dl>
        <p className="text-xs text-muted">{data.rank.observations} usable daily values in the past year. Rank and percentile require {data.rank.required}.
          {data.rank.status === 'no_current_value' ? ' The latest capture has no usable 30-day value.' : ''}
          {data.rank.status === 'flat_history' ? ' The historical range is flat, so rank is undefined.' : ''}</p>
        {data.rank.observations > 0 && <TimeSeriesChart height={210} unit="%" numericTimeAxis showDots lineType="linear"
          data={data.history.map(row => ({ date: row.date, value: row.iv }))} series={[{ key: 'value', name: '30-day ATM IV', color: '#62d5ed' }]} />}
      </>}
  </Panel>
}
