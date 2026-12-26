import { useEffect, useRef } from 'react'
import { SegmentedControl } from '../Controls'
import { ErrorState, LoadingState } from '../LoadingState'
import { TimeSeriesChart } from '../TimeSeriesChart'
import { isUnavailable, useOptions } from '../../hooks/useOptions'
import { CALL_COLOR, contractCode, fmtCount, fmtGreek, fmtIv, fmtPrice, fmtQuote, fmtStrike, fmtUsd, isoDay, PUT_COLOR, utcMinute } from '../../lib/optionsFlow'
import { quoteMid } from '../../lib/optionsTrading'
import type { OptionsHistoryPoint } from '../../../shared/types/optionsAnalytics'
import { useOptionsFlow } from './OptionsFlowContext'
import { SignedGexNote } from './OptionsShared'

type Metric = { key: keyof OptionsHistoryPoint; label: string; unit: string; scale?: number; format: (value: number | null) => string }
const METRICS: Metric[] = [
  { key: 'midpoint', label: 'Bid/ask midpoint', unit: '', format: fmtQuote },
  { key: 'open_interest', label: 'Open interest', unit: 'contracts', format: v => fmtCount(v) },
  { key: 'volume', label: 'Volume', unit: 'contracts', format: v => fmtCount(v) },
  { key: 'iv', label: 'IV', unit: '%', scale: 100, format: v => fmtIv(v, 2) },
  { key: 'future_price', label: 'Future price', unit: 'USD/barrel', format: fmtPrice },
  { key: 'delta', label: 'Delta', unit: 'index', format: v => fmtGreek(v, 3) },
  { key: 'gamma', label: 'Gamma', unit: '', format: v => fmtGreek(v) },
  { key: 'gamma_oi', label: 'Gamma OI', unit: '', format: v => fmtGreek(v, 3) },
  { key: 'signed_gex_proxy', label: 'Signed GEX Proxy', unit: 'USD', format: v => fmtUsd(v, true) }
]

/** Side panel with the history of one contract (strike × call/put) of the selected expiry. */
export function OptionsStrikeDetail() {
  const { strike, future, expiry, filters, symbol, priceUnit, openStrike, closeStrike } = useOptionsFlow()
  const close = useRef<HTMLButtonElement>(null)
  const history = useOptions('strike-history', strike && future && expiry
    ? {
      future: future.local_symbol,
      expiry: expiry.expiry,
      class: expiry.trading_class,
      strike: strike.strike,
      right: strike.right,
      end: filters.asOf?.slice(
        0,
        10
      )
    } : null)

  useEffect(() => {
    if (!strike) return
    close.current?.focus()
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closeStrike()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [strike, closeStrike])

  if (!strike || !future || !expiry) return null
  const data = history.data && !isUnavailable(history.data) ? history.data : null
  const current = data && data.contract.strike === strike.strike && data.contract.right === strike.right ? data : null
  const points = (current?.points ?? []).filter(point => !filters.asOf || Date.parse(point.captured_at) <= Date.parse(filters.asOf))
    .map(point => ({ ...point, midpoint: quoteMid({ ...point, status: point.observation_status }) }))
  const latest = points.at(-1)
  const prior = latest && points.filter(point => point.trading_date < latest.trading_date).at(-1)
  const premiumChange = latest?.midpoint != null && prior?.midpoint != null ? latest.midpoint - prior.midpoint : null
  const commodity = symbol !== 'CL'
  const metrics = commodity ? METRICS.filter(metric => metric.key !== 'signed_gex_proxy' && metric.key !== 'gamma_oi')
    .map(metric => metric.key === 'future_price' || metric.key === 'midpoint' ? { ...metric, unit: priceUnit, format: fmtQuote } : metric) : METRICS
  const title = `${contractCode(future)} · ${commodity ? fmtQuote(strike.strike) : fmtStrike(strike.strike)} ${strike.right === 'C' ? 'CALL' : 'PUT'}`

  return <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true" aria-label={title}>
    <button type="button" aria-label="Close strike detail" className="absolute inset-0 bg-black/50" onClick={closeStrike} />
    <aside className="relative flex h-full w-full max-w-[720px] flex-col overflow-y-auto border-l border-edge bg-ink shadow-2xl">
      <header className="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-3 border-b border-edge bg-ink/95 px-5 py-4 backdrop-blur">
        <div>
          <p className="text-[10px] font-bold uppercase tracking-[0.2em]" style={{ color: strike.right === 'C' ? CALL_COLOR : PUT_COLOR }}>Strike detail</p>
          <h2 className="text-xl font-bold text-white">{title}</h2>
          <p className="text-xs text-muted">Option expiry {isoDay(expiry.expiry)} · {expiry.trading_class}{current ? ` · ${current.contract.local_symbol}` : ''}</p>
        </div>
        <div className="flex items-center gap-2">
          <SegmentedControl
            label="Call or put"
            value={strike.right}
            onChange={right => openStrike(
              strike.strike,
              right
            )}
            options={[
              {
                value: 'C',
                label: 'Call'
              },
              {
                value: 'P',
                label: 'Put'
              }
            ]}
          />
          <button
            ref={close}
            type="button"
            onClick={closeStrike}
            className="rounded-md border border-edge px-3 py-1.5 text-xs text-muted hover:text-white"
          >Close ✕</button>
        </div>
      </header>
      <div className="space-y-4 p-5">
        {history.error ? <ErrorState message={history.error} /> : !current ? <LoadingState label="Loading strike history…" /> : <>
          <p className={`text-xs ${current.coverage.missing ? 'text-amber' : 'text-muted'}`}>
            Observed in {current.coverage.observed} of {current.coverage.expiry_snapshots} snapshots of this expiry{current.coverage.missing ? ` · ${current.coverage.missing} missing (gaps are left blank)` : ''}.
            {latest ? ` Latest ${utcMinute(latest.captured_at)}.` : ''}
            {points.length === 1 ? ' One snapshot so far: history builds as the collector runs.' : ''}
            {filters.asOf ? ` Replay: history up to ${filters.asOf.slice(0, 10)}.` : ''}
          </p>
          {latest && <p className="text-xs text-muted">
            Premium in {priceUnit} · bid {fmtQuote(latest.bid)} · ask {fmtQuote(latest.ask)} · last {fmtQuote(latest.last)}
            {prior && <> · midpoint change since {utcMinute(prior.captured_at)} UTC {fmtQuote(premiumChange)}</>}
          </p>}
          {latest ? <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-edge bg-edge sm:grid-cols-4">
            {metrics.map(metric => <div key={metric.key} className="bg-panel px-3 py-2">
              <dt className="text-[10px] uppercase tracking-wider text-muted">{metric.label}</dt>
              <dd className="font-mono text-sm text-foreground">{metric.format(latest[metric.key] as number | null)}</dd>
            </div>)}
          </dl> : null}
          <div className="grid gap-3 sm:grid-cols-2">
            {metrics.map(metric => <div key={metric.key} className="rounded-lg border border-edge bg-panel p-3">
              <p className="mb-1 text-xs font-semibold text-foreground">{metric.label}</p>
              <TimeSeriesChart
                height={150}
                unit={metric.unit}
                numericTimeAxis
                showDots
                lineType="linear"
                tickDigits={2}
                zeroLine={metric.key === 'signed_gex_proxy'}
                data={points.map(point => {
                  const value = point[metric.key] as number | null
                  return { date: point.captured_at, value: value == null ? null : value * (metric.scale ?? 1) }
                })}
                series={[{ key: 'value', name: metric.label, color: strike.right === 'C' ? CALL_COLOR : PUT_COLOR }]}
              />
            </div>)}
          </div>
          {commodity ? null : <SignedGexNote definition={current.definitions.signed_gex_proxy} />}
        </>}
      </div>
    </aside>
  </div>
}
