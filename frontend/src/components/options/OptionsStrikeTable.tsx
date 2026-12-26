import { Link, useLocation } from 'react-router-dom'
import { OptionsCaptureCoverage, OptionsCaptureHistory } from './OptionsCaptureCoverage'
import { ChainAnalytics } from './ChainAnalytics'
import { useMemo, useState } from 'react'
import { SegmentedControl } from '../Controls'
import { ErrorState, LoadingState } from '../LoadingState'
import { isUnavailable, useOptions } from '../../hooks/useOptions'
import { COMPARE_LABELS, fmtCount, fmtGreek, fmtIv, fmtQuote, fmtStrike, fmtUsd, fmtVolPoints, inStrikeWindow, sortRows, type ComparePreset, type SortDirection } from '../../lib/optionsFlow'
import type { OptionsChainRow } from '../../../shared/types/optionsAnalytics'
import { QUOTE_FEED, quoteMid } from '../../lib/optionsTrading'
import { useOptionsFlow } from './OptionsFlowContext'
import { MissingSnapshot, Panel, UpdatingTag } from './OptionsShared'

type Column = {
  key: keyof OptionsChainRow;
  label: string;
  title?: string;
  format: (row: OptionsChainRow) => string;
  flag?: (row: OptionsChainRow) => string | null;
  tone?: boolean
}

const FLAG_TEXT: Record<string, string> = {
  no_base: 'No comparison value (no snapshot, or the contract was not observed then)', no_current: 'No current value',
  no_earlier_oi_session: 'Both captures carry the same or a later exchange OI session',
  comparison_not_earlier: 'The comparison capture must be earlier', source_mismatch: 'The capture feeds differ',
  from_zero: 'Comparison value was zero (no % change)', zero_to_zero: 'Zero in both snapshots',
  insufficient_history: 'Not enough trailing volume history', zero_baseline: 'Trailing average is zero',
  low_baseline: 'Trailing average too small for a ratio'
}
const flagText = (flag: string | null) => flag ? FLAG_TEXT[flag] ?? flag.replaceAll('_', ' ') : null

function columns(preset: ComparePreset, commodity: boolean): Column[] {
  const market: Column[] = [
    { key: 'bid', label: 'Bid', format: r => fmtQuote(r.bid) },
    { key: 'ask', label: 'Ask', format: r => fmtQuote(r.ask) },
    { key: 'last', label: 'Last', format: r => fmtQuote(r.last) },
    { key: 'midpoint', label: 'Mid', title: 'Calculated from observed bid and ask', format: r => fmtQuote(quoteMid(r)) },
    { key: 'market_data_type', label: 'Feed', format: r => r.market_data_type == null ? '—' : QUOTE_FEED[r.market_data_type] ?? '—' }
  ]
  const greeks: Column[] = [
    { key: 'delta', label: 'Delta', format: r => fmtGreek(r.delta) },
    { key: 'theta', label: 'Theta', format: r => fmtGreek(r.theta) },
    { key: 'vega', label: 'Vega', format: r => fmtGreek(r.vega) }
  ]
  return [
    { key: 'strike', label: 'Strike', format: r => commodity ? fmtQuote(r.strike) : fmtStrike(r.strike) },
    { key: 'right', label: 'C/P', format: r => r.right },
    ...market,
    { key: 'open_interest', label: 'OI', format: r => fmtCount(r.open_interest) },
    {
      key: 'oi_change_previous',
      label: 'ΔOI 1D',
      title: 'vs previous snapshot',
      format: r => fmtCount(
        r.oi_change_previous,
        true
      ),
      flag: r => flagText(r.oi_change_flag_previous),
      tone: true
    },
    { key: 'oi_change_1w', label: 'ΔOI 1W', format: r => fmtCount(r.oi_change_1w, true), flag: r => flagText(r.oi_change_flag_1w), tone: true },
    { key: 'oi_change_1m', label: 'ΔOI 1M', format: r => fmtCount(r.oi_change_1m, true), flag: r => flagText(r.oi_change_flag_1m), tone: true },
    { key: 'volume', label: 'Volume', format: r => fmtCount(r.volume) },
    { key: 'volume_oi', label: 'Vol / OI', format: r => r.volume_oi == null ? '—' : `${r.volume_oi.toFixed(2)}×`,
      flag: r => r.volume == null ? 'Volume missing' : r.open_interest == null ? 'OI missing' : r.open_interest === 0 ? 'OI is zero' : null },
    {
      key: 'volume_change_matched',
      label: 'ΔVolume',
      title: 'Versus the latest time-matched earlier session',
      format: r => fmtCount(
        r.volume_change_matched,
        true
      ),
      tone: true
    },
    {
      key: 'volume_avg',
      label: 'Avg Volume',
      title: 'Trailing mean of prior trading days',
      format: r => r.volume_avg == null ? '—' : r.volume_avg.toFixed(1),
      flag: r => r.volume_avg == null ? `${r.volume_avg_count} prior days` : null
    },
    {
      key: 'volume_spike',
      label: 'Volume Spike',
      title: 'Current / trailing average',
      format: r => r.volume_spike == null ? '—' : `${r.volume_spike.toFixed(2)}×`,
      flag: r => flagText(r.volume_spike_flag)
    },
    { key: 'iv', label: 'IV', format: r => fmtIv(r.iv), flag: r => r.iv_source },
    {
      key: `iv_change_vol_points_${preset}`,
      label: `ΔIV ${preset === 'previous' ? '1D' : COMPARE_LABELS[preset]}`,
      title: 'Vol points',
      format: r => fmtVolPoints(r[`iv_change_vol_points_${preset}`]),
      tone: true
    },
    { key: 'gamma', label: 'Gamma', format: r => fmtGreek(r.gamma) },
    ...greeks,
    ...(commodity ? [] : [{ key: 'signed_gex_proxy' as const, label: 'GEX Proxy',
      title: 'Signed GEX Proxy, USD per 1% move (+calls / −puts). Not dealer gamma.',
      format: (r: OptionsChainRow) => fmtUsd(r.signed_gex_proxy), tone: true }])
  ]
}

/** Sortable per-contract table of the selected expiry (chain endpoint). */
export function OptionsStrikeTable() {
  const { base, comparePreset, filters, openStrike, symbol, priceUnit, expiry, exerciseStyle, setFilter } = useOptionsFlow()
  const chain = useOptions('chain', base)
  const { search } = useLocation()
  const [side, setSide] = useState<'all' | 'C' | 'P'>('all')
  const [sort, setSort] = useState<{ key: keyof OptionsChainRow; direction: SortDirection }>({ key: 'strike', direction: 'asc' })
  const preset = comparePreset ?? 'previous'
  const commodity = symbol !== 'CL'
  const cols = useMemo(() => columns(preset, commodity), [preset, commodity])
  const data = chain.data && !isUnavailable(chain.data) ? chain.data : null
  const futurePrice = data?.snapshots.current.snapshot?.future_price ?? null
  const rows = useMemo(() => {
    if (!data) return []
    const filtered = inStrikeWindow(data.contracts, futurePrice, filters.window).filter(row => side === 'all' || row.right === side)
    return sortRows(filtered, sort.key, sort.direction)
  }, [data, futurePrice, filters.window, side, sort])
  const setSortKey = (key: keyof OptionsChainRow) => setSort(current => ({
    key,
    direction: current.key === key && current.direction === 'desc' ? 'asc' : current.key === key ? 'desc' : key === 'strike' ? 'asc' : 'desc'
  }))
  const missing = data ? (['previous', '1w', '1m'] as const).filter(key => data.snapshots[key].status !== 'ok') : []

  return <>
  {!chain.loading && data?.analytics && <ChainAnalytics analytics={data.analytics} />}
  <Panel
    title={commodity ? "Options chain" : "Strike table"}
    subtitle={`${rows.length} contracts in range · sorted by ${cols.find(c => c.key === sort.key)?.label ?? sort.key} ${sort.direction === 'asc' ? '↑' : '↓'} · click a row for strike history`}
    actions={<>
      <UpdatingTag loading={chain.loading && data != null} />
      <SegmentedControl
        label="Contract side"
        value={side}
        onChange={setSide}
        options={[
          {
            value: 'all',
            label: 'Calls + puts'
          },
          {
            value: 'C',
            label: 'Calls'
          },
          {
            value: 'P',
            label: 'Puts'
          }
        ]}
      />
    </>}
  >
    {chain.error ? <ErrorState message={chain.error} /> : !data ? <LoadingState label="Loading strike table…" /> : <>
      <OptionsCaptureCoverage data={data} />
      {base && <OptionsCaptureHistory key={JSON.stringify(base)} base={base} onReplay={at => setFilter('asOf', at)} />}
      {!commodity && <p className="text-xs text-muted">
        See <Link className="text-accent-text hover:underline" to="/options-flow/gamma">Gamma</Link> for capture-level gamma, vanna and charm and{' '}
        <Link className="text-accent-text hover:underline" to={`/options-flow/volatility${search}`}>Volatility</Link> for expected moves.
      </p>}
      {expiry ? <p className="text-xs text-muted">
        Prices in {priceUnit} · IBKR multiplier {fmtCount(expiry.multiplier)}
        {exerciseStyle ? ` · ${exerciseStyle}-style exercise` : ''}.
        Bid, ask and last are observed prices. Midpoint is calculated. IV and Greeks use IBKR model or quote
          estimates. Bid/ask IV can be averaged when model IV is unavailable.
      </p> : null}
      {data.baseline.trading_dates.length > 0 && <p className="text-xs text-muted">ΔVolume compares with the time-matched capture from {data.baseline.trading_dates.at(-1)}.</p>}
      {missing.length ? <div className="space-y-0.5">
        {missing.map(key => <MissingSnapshot
          key={key}
          compact
          label={`ΔOI ${key === 'previous' ? '1D' : COMPARE_LABELS[key]}`}
          resolution={data.snapshots[key]}
        />)}
      </div> : null}
      {filters.compare === 'custom' ? <p className="text-[11px] text-muted">ΔIV uses Previous: the table compares against Previous / 1W / 1M only.</p> : null}
      <div className="max-h-[560px] overflow-auto rounded-lg border border-edge">
        <table className="w-full min-w-[1080px] text-left text-xs">
          <thead className="sticky top-0 z-10 bg-panel text-muted shadow-[0_1px_0_rgb(var(--color-edge))]"><tr>
            {cols.map(col => <th
              key={String(col.key)}
              title={col.title}
              aria-sort={sort.key === col.key ? (sort.direction === 'asc' ? 'ascending' : 'descending') : 'none'}
              className={`whitespace-nowrap px-2 py-2 font-medium ${col.key === 'strike' || col.key === 'right' ? '' : 'text-right'}`}
            >
              <button type="button" onClick={() => setSortKey(col.key)} className={`hover:text-foreground ${sort.key === col.key ? 'text-accent-text' : ''}`}>
                {col.label}{sort.key === col.key ? (sort.direction === 'asc' ? ' ↑' : ' ↓') : ''}
              </button>
            </th>)}
          </tr></thead>
          <tbody>{rows.map(row => {
            const atm = futurePrice != null && Math.abs(row.strike - futurePrice) / futurePrice < 0.005
            return <tr
              key={`${row.strike}${row.right}`}
              onClick={() => openStrike(
                row.strike,
                row.right
              )}
              className={`cursor-pointer border-t border-edge/60 hover:bg-hover ${atm ? 'bg-white/[0.03]' : ''}`}
            >
              {cols.map(col => {
                const raw = row[col.key]
                const flag = col.flag?.(row) ?? null
                const tone = col.tone && typeof raw === 'number' && raw !== 0 ? raw > 0 ? 'text-positive' : 'text-negative' : ''
                return <td
                  key={String(col.key)}
                  title={flag ?? undefined}
                  className={`whitespace-nowrap px-2 py-1.5 font-mono ${col.key === 'strike' || col.key === 'right' ? '' : 'text-right'} ${tone} ${col.key === 'right' ? (row.right === 'C' ? 'text-cyan' : 'text-pink-400') : ''} ${raw == null && flag ? 'cursor-help text-muted underline decoration-dotted' : ''}`}
                >
                  {col.format(row)}
                </td>
              })}
            </tr>
          })}</tbody>
        </table>
      </div>
      <p className="text-[11px] text-muted">Blank (—) means no value. Hover a dotted blank for the reason. {data.notes[0]}</p>
    </>}
  </Panel>
  </>
}
