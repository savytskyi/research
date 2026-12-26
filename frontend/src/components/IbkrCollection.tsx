import { fetchApi } from '../lib/http.ts'
import { useCallback, useEffect, useState } from 'react'
import { LabelBadge } from './SignalBadge'
import { ibkrFreshnessMeta, ibkrRows, instant, observation, relative } from '../lib/dataSources'
import type { IbkrCollection as Collection } from '../../shared/types/dataSources'

// /api/ibkr/status runs a Python status query (options/collection_status.py); once a minute is plenty.
const REFRESH_MS = 60_000

/** Direct IBKR collection on this host: per dataset, when it was last collected, the newest observation, when the
 *  next collection is expected and the latest failure. Staleness follows each dataset's calendar. */
export function IbkrCollection({ now, commodityOnly = false }: { now: number; commodityOnly?: boolean }) {
  const [data, setData] = useState<Collection | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const response = await fetchApi('/api/ibkr/status', { cache: 'no-store', signal })
      const body = await response.json() as { collection?: Collection; error?: string }
      if (!response.ok || !body.collection) throw new Error(body.error || `Request failed: ${response.status}`)
      if (!signal.aborted) {
        setData(body.collection)
        setError(null)
      }
    } catch (reason) {
      if (!signal.aborted) setError(reason instanceof Error ? reason.message : 'Could not load IBKR status')
    }
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      void load(controller.signal)
    }, REFRESH_MS)
    return () => {
      controller.abort()
      clearInterval(timer)
    }
  }, [load])
  if (!data) return error ? <p className="text-xs text-negative">IBKR collection status unavailable: {error}</p> : null
  const commodity = data.commodity_options
  if (commodityOnly) return commodity ? <CommodityOptionsStatus markets={commodity} now={now} /> : null
  const tws = data.tws
  return (<>
    <section className="rounded-xl border border-edge bg-panel p-5">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-xs font-bold uppercase tracking-[0.16em] text-muted">IBKR collection</h2>
        <span className="text-xs text-muted">
          {tws ? <>TWS {tws.host}:{tws.port} <span className={tws.expected_offline || tws.reachable == null ? 'text-muted' : tws.reachable ? 'text-positive' : 'text-negative'}>
            {tws.expected_offline ? 'outside connection hours' : tws.reachable == null ? 'awaiting preflight' :
              tws.reachable ? 'reachable' : `unreachable since ${instant(tws.unreachable_since)}`}
          </span> · checked {relative(
            tws.checked_at,
            now
          )}</> : 'TWS not checked yet'}
        </span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[900px] text-left text-xs">
          <thead>
            <tr className="text-muted">
              <th className="py-1 pr-3 font-medium">Dataset</th>
              <th className="pr-3 font-medium">State</th>
              <th className="pr-3 font-medium">Last collection</th>
              <th className="pr-3 font-medium">Latest observation</th>
              <th className="pr-3 font-medium" title="The newest observation the schedule requires by now">Expected</th>
              <th className="pr-3 font-medium">Next collection</th>
              <th className="font-medium">Last failure</th>
            </tr>
          </thead>
          <tbody>
            {ibkrRows(data.freshness).map(row => (
              <tr key={row.id} className="border-t border-edge/60 align-top">
                <td className="py-1.5 pr-3 text-foreground" title={row.cadence}>{row.label}</td>
                <td className="pr-3" title={row.rule}><LabelBadge label={ibkrFreshnessMeta[row.state].label} tone={ibkrFreshnessMeta[row.state].tone} /></td>
                <td className="pr-3">{relative(row.last_collection_at, now)}</td>
                <td className="pr-3">
                  {row.last_observation && row.last_observation.length > 10 ? relative(
                    row.last_observation,
                    now
                  ) : observation(row.last_observation)}
                </td>
                <td className="pr-3 text-muted">
                  {row.expected_observation && row.expected_observation.length > 10 ? instant(row.expected_observation) : observation(row.expected_observation)}
                </td>
                <td className="pr-3">{relative(row.next_expected_at, now)}</td>
                <td className={row.state === 'failing' ? 'text-negative' : 'text-muted'} title={row.last_failure?.error ?? undefined}>
                  {row.last_failure ? `${relative(row.last_failure.at, now)}${row.last_failure.error ? ` · ${row.last_failure.error.slice(0, 80)}` : ''}` : '—'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {data.problems.length ? <ul className="mt-3 list-disc space-y-1 pl-5 text-xs text-amber">
        {data.problems.map(problem => <li key={problem}>
          {problem}
        </li>)}
      </ul> : null}
    </section>
    {commodity ? <CommodityOptionsStatus markets={commodity} now={now} /> : null}
  </>)
}


const coverage = (value: number | null) => value == null ? '—' : `${value}%`

function CommodityOptionsStatus({ markets, now }: {
  markets: NonNullable<Collection['commodity_options']>; now: number
}) {
  return <section id="commodity-options" className="scroll-mt-24 rounded-xl border border-edge bg-panel p-5">
    <h2 className="mb-1 text-sm font-bold text-foreground">Commodity options collection</h2>
    <p className="mb-3 text-xs text-muted">Field coverage is the share of requested options that returned a value in the last usable capture.</p>
    <div className="overflow-x-auto">
      <table className="w-full min-w-[960px] text-left text-xs">
        <thead><tr className="text-muted">
          {['Product', 'Latest attempt', 'Last usable capture', 'Coverage', 'History', 'Provider messages'].map(label =>
            <th key={label} scope="col" className="pb-2 pr-3 font-medium">{label}</th>)}
        </tr></thead>
        <tbody>{Object.entries(markets).map(([symbol, row]) => {
          const success = row.last_success
          const attempt = row.last_attempt
          return <tr key={symbol} className="border-t border-edge/60 align-top">
            <th scope="row" className="py-2 pr-3 text-foreground">{symbol}</th>
            <td className="py-2 pr-3">
              {attempt ? <><span className={attempt.status === 'failed' ? 'text-negative' : ''}>
                {attempt.status}
              </span> · {relative(
                attempt.started_at,
                now
              )}</> : 'Awaiting collection'}
              <div className="mt-1 text-muted">{row.windows.map(window => `${window.start}–${window.end}`).join(', ')} ET</div>
            </td>
            <td className="py-2 pr-3">{success ? relative(success.finished_at, now) : '—'}</td>
            <td className="py-2 pr-3">
              {success ? <>
                {success.observed_contracts}/{success.contracts_requested} options · {success.expiries_count} expiries · {success.futures_count} futures
                <div className="mt-1 text-muted">Bid/ask {coverage(success.bid_ask_coverage)} · OI {coverage(success.oi_coverage)} · volume {coverage(success.volume_coverage)} · IV {coverage(success.iv_coverage)} · Greeks {coverage(success.greeks_coverage)}</div>
              </> : '—'}
            </td>
            <td className="py-2 pr-3">{row.history.runs ? <>{row.history.runs} captures<br />{row.history.first_date} → {row.history.last_date}</> : '—'}</td>
            <td className="max-w-80 py-2 text-muted">
              {attempt?.error ? <div className="text-negative">{attempt.error}</div> : null}
              {row.provider_errors.map(({ code, message }) => <div key={code ?? message}>{code == null ? '' : `IBKR ${code} · `}{message}</div>)}
              {!attempt?.error && !row.provider_errors.length ? '—' : null}
            </td>
          </tr>
        })}</tbody>
      </table>
    </div>
  </section>
}
