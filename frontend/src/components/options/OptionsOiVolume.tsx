import { useMemo, useState } from 'react'
import { SegmentedControl } from '../Controls'
import { ErrorState, LoadingState } from '../LoadingState'
import { isUnavailable, useOptions } from '../../hooks/useOptions'
import { CALL_COLOR, COMPARE_LABELS, COMPARE_PRESETS, fmtCount, utcMinute, inStrikeWindow, NEUTRAL_COLOR, PUT_COLOR } from '../../lib/optionsFlow'
import { useOptionsFlow } from './OptionsFlowContext'
import { CommodityExpiryOverview } from './CommodityExpiryOverview'
import { OptionsHeatmap } from './OptionsHeatmap'
import { OptionsStrikeTable } from './OptionsStrikeTable'
import { MissingSnapshot, Panel, StrikeChart, UpdatingTag, type StrikeSeries, type TooltipExtra } from './OptionsShared'
import { fixed, type Reading } from '../../lib/numbers'

const count = (value: number | null) => fmtCount(value)
const signed = (value: number | null) => fmtCount(value, true)
const ratio = (value: number | null) => value == null ? '—' : `${value.toFixed(2)}×`
const axisCount = (value: number) => fmtCount(Math.abs(value))

const OI_SERIES: StrikeSeries[] = [
  { key: 'call_oi', name: 'Call OI', color: CALL_COLOR, right: 'C', stack: 'oi', format: count },
  { key: 'put_oi', name: 'Put OI (below zero)', color: PUT_COLOR, right: 'P', stack: 'oi', mirror: true, format: count }
]
const CHANGE_SERIES: StrikeSeries[] = [
  { key: 'call_oi_change', name: 'Call ΔOI', color: CALL_COLOR, right: 'C', format: signed },
  { key: 'put_oi_change', name: 'Put ΔOI', color: PUT_COLOR, right: 'P', format: signed },
  { key: 'total_oi_change', name: 'Net ΔOI (calls + puts)', color: NEUTRAL_COLOR, kind: 'line', format: signed }
]
const VOLUME_SERIES: StrikeSeries[] = [
  { key: 'call_volume', name: 'Call volume', color: CALL_COLOR, right: 'C', stack: 'volume', format: count },
  { key: 'put_volume', name: 'Put volume (below zero)', color: PUT_COLOR, right: 'P', stack: 'volume', mirror: true, format: count }
]
const VOLUME_OI_SERIES: StrikeSeries[] = [
  { key: 'call_volume_oi', name: 'Calls', color: CALL_COLOR, right: 'C', format: ratio },
  { key: 'put_volume_oi', name: 'Puts', color: PUT_COLOR, right: 'P', format: ratio }
]
const VOLUME_OI_EXTRAS: TooltipExtra[] = [
  { key: 'call_volume', name: 'Call volume', format: count },
  { key: 'put_volume', name: 'Put volume', format: count }
]
const SPIKE_SERIES: StrikeSeries[] = [
  { key: 'call_volume_spike', name: 'Call volume / trailing avg', color: CALL_COLOR, right: 'C', format: ratio },
  { key: 'put_volume_spike', name: 'Put volume / trailing avg', color: PUT_COLOR, right: 'P', format: ratio }
]
const average = (value: Reading) => fixed(value, 1)
const SPIKE_EXTRAS: TooltipExtra[] = [
  { key: 'call_volume', name: 'Call volume (current)', format: count }, { key: 'call_volume_avg', name: 'Call trailing avg', format: average },
  { key: 'put_volume', name: 'Put volume (current)', format: count }, { key: 'put_volume_avg', name: 'Put trailing avg', format: average }
]

export function OptionsOiVolume() {
  const { base, compare, filters, openStrike, symbol } = useOptionsFlow()
  // Chart 2 has its own comparison selector; it follows the global one until changed.
  const [localCompare, setLocalCompare] = useState<string | null>(null)
  const [volumeMode, setVolumeMode] = useState<'spike' | 'oi'>('spike')
  const changeCompare = localCompare ?? (compare === 'prior' ? 'previous' : compare)
  const oi = useOptions('oi', base ? { ...base, compare: changeCompare } : null)
  const volume = useOptions('volume', base)
  const oiData = oi.data && !isUnavailable(oi.data) ? oi.data : null
  const volumeData = volume.data && !isUnavailable(volume.data) ? volume.data : null
  const futurePrice = oiData?.future_price ?? volumeData?.future_price ?? null
  const oiRows = useMemo(() => inStrikeWindow(oiData?.strikes ?? [], futurePrice, filters.window), [oiData, futurePrice, filters.window])
  const volumeRows = useMemo(() => inStrikeWindow(volumeData?.strikes ?? [], futurePrice, filters.window), [volumeData, futurePrice, filters.window])
  const comparison = oiData?.snapshots.comparison
  const compareKey = comparison?.key ?? changeCompare
  const compareOptions = [
    ...COMPARE_PRESETS.filter(value => value !== 'prior').map(value => ({ value, label: COMPARE_LABELS[value] })),
    ...(filters.compare === 'custom' && filters.customDate ? [{ value: filters.customDate, label: filters.customDate }] : [])
  ]
  const baseline = volumeData?.baseline
  const spikesMissing = volumeRows.every(row => row.call_volume_spike == null && row.put_volume_spike == null)

  if (oi.error || volume.error) return <ErrorState message={oi.error || volume.error || ''} />
  if (!oiData || !volumeData) return <LoadingState label="Loading open interest and volume…" />
  if (oiData.status !== 'ok') return <MissingSnapshot label="Current" resolution={oiData.snapshots.current} />

  return <div className="space-y-4">
    <div className="grid gap-4 2xl:grid-cols-2">
      <Panel title="Open Interest by Strike" subtitle="Calls above zero, puts below. Click a bar for its strike history.">
        <StrikeChart rows={oiRows} series={OI_SERIES} futurePrice={futurePrice} yFormat={axisCount} onSelect={openStrike} />
        <p className="text-[11px] text-muted">{oiData.notes[0]}</p>
      </Panel>
      <Panel
        title="Change in OI"
        subtitle={comparison?.snapshot && oiData.snapshots.current.snapshot
          ? `${utcMinute(oiData.snapshots.current.snapshot.captured_at)} vs ${utcMinute(comparison.snapshot.captured_at)}`
          : 'Current vs comparison snapshot'}
        actions={<><UpdatingTag loading={oi.loading} />
          <SegmentedControl label="OI change comparison" value={changeCompare} onChange={setLocalCompare} options={compareOptions} /></>}
      >
        {comparison && comparison.status !== 'ok'
          ? <MissingSnapshot label={COMPARE_LABELS[compareKey] ?? compareKey} resolution={comparison} />
          : oiData.comparison_issue ? <p className="text-sm text-amber">
            OI change needs an earlier capture with an earlier exchange OI session.
          </p> : <StrikeChart rows={oiRows} series={CHANGE_SERIES} futurePrice={futurePrice} yFormat={value => fmtCount(value, true)} onSelect={openStrike}
              emptyLabel="No comparable OI observations in this strike range." />}
        {comparison?.requested_date && comparison.snapshot && comparison.requested_date !== comparison.snapshot.trading_date
          ? <p className="text-[11px] text-amber">Requested {comparison.requested_date}; nearest earlier snapshot {comparison.snapshot.trading_date} used.</p> : null}
      </Panel>
      <Panel title="Daily Volume by Strike" subtitle="Session volume at the current snapshot. Calls above zero, puts below.">
        <StrikeChart rows={volumeRows} series={VOLUME_SERIES} futurePrice={futurePrice} yFormat={axisCount} onSelect={openStrike} />
        <p className="text-[11px] text-muted">{volumeData.notes[0]}</p>
      </Panel>
      <Panel title={volumeMode === 'oi' ? 'Volume / Open Interest' : 'Volume Spike'}
        subtitle={volumeMode === 'oi'
          ? 'Session volume divided by reported OI for each contract in the selected capture. A ratio needs positive OI.'
          : `Session volume divided by the time-matched average over up to ${baseline?.lookback ?? 20} earlier trading days.`}
        actions={<SegmentedControl label="Volume comparison" value={volumeMode} onChange={setVolumeMode}
          options={[{ value: 'spike', label: 'vs history' }, { value: 'oi', label: 'vs OI' }]} />}>
        {volumeMode === 'oi' ? <StrikeChart rows={volumeRows} series={VOLUME_OI_SERIES}
          extras={VOLUME_OI_EXTRAS} futurePrice={futurePrice} yFormat={ratio} onSelect={openStrike}
          emptyLabel="No contracts with both volume and positive OI in this strike range." /> : spikesMissing
          ? <div className="flex min-h-40 flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-amber/40 bg-amber/5 p-4 text-center text-sm">
              <p className="font-semibold text-amber">No volume spike yet</p>
              <p className="text-xs text-muted">A ratio needs at least {baseline?.min_periods ?? 5} prior trading days of volume; {baseline?.snapshots ?? 0} collected so far{baseline?.trading_dates.length ? ` (${baseline.trading_dates[0]} → ${baseline.trading_dates.at(-1)})` : ''}.</p>
            </div>
          : <StrikeChart
            rows={volumeRows}
            series={SPIKE_SERIES}
            extras={SPIKE_EXTRAS}
            futurePrice={futurePrice}
            zeroLine={false}
            referenceY={{
              value: 1,
              label: '1× = average'
            }}
              yFormat={value => `${value.toFixed(1)}×`}
            onSelect={openStrike}
          />}
      </Panel>
    </div>
    {symbol === 'CL' && <><CommodityExpiryOverview view="positioning" /><OptionsStrikeTable /></>}
    <OptionsHeatmap />
  </div>
}
