import type { EnergySeries } from '../../shared/types/energy'
import { useMemo, useState } from 'react'
import { useApi } from '../hooks/useApi'
import { withGaps, rangePoints, availableRanges, energyApi } from '../lib/energy'
import { LoadingState, ErrorState } from './LoadingState'
import { TimeSeriesChart } from './TimeSeriesChart'
import { comparability, normalizationPlan, normalizedValue } from '../../shared/lib/dataQuality'

export function EnergySourceComparison({ active, candidates }: { active: EnergySeries; candidates: EnergySeries[] }) {
  const [chosen, setChosen] = useState('')
  const [open, setOpen] = useState(false)
  const peers = candidates.filter(series => series.source !== active.source && series.country === active.country && series.product === active.product && series.metric === active.metric && series.commodity === active.commodity && series.facility === active.facility && series.origin_country === active.origin_country && series.destination_country === active.destination_country)
  const peer = peers.find(s => s.id === chosen) || peers[0]
  if (!peer) return null
  return <>
    <button
      className="text-sm text-accent-text"
      onClick={() => setOpen(!open)}
      aria-expanded={open}
    >
      {open ? 'Hide source comparison' : 'Compare sources'}
    </button>
    {open ? <>
      <label className="text-sm">Compare source <select
        className="bg-ink p-2"
        value={peer.id}
        onChange={e => setChosen(e.target.value)}
      >
        {peers.map(s => <option
          key={s.id}
          value={s.id}
        >{s.source} · {s.title}{comparability(
          active,
          s
        ).status === 'not_comparable' ? ' · separate definition' : ''}</option>)}
      </select></label>
      <Comparison
        key={`${active.id}/${peer.id}`}
        active={active}
        peer={peer}
      />
    </> : null}
  </>
}

function Comparison({ active, peer }: { active: EnergySeries; peer: EnergySeries }) {
  const [leftRange, setLeftRange] = useState('MAX')
  const [rightRange, setRightRange] = useState('MAX')
  const left = useApi(signal => energyApi.chart(active.id, signal), [active.id])
  const right = useApi(signal => energyApi.chart(peer.id, signal), [peer.id])
  const check = comparability(active, peer)
  const { chart, disagreement } = useMemo(() => {
    // Convertible units share an axis only after each series' documented normalization.
    const convert = check.status === 'convertible'
    const values = (series: EnergySeries, points: Array<{ date: string; value: number | null }>) => {
      const plan = normalizationPlan(series)
      return new Map(withGaps(points, series.frequency).map(p => [p.date, convert ? normalizedValue(p.value, plan, p.date, series.frequency) : p.value]))
    }
    const a = values(active, left.data?.points || [])
    const b = values(peer, right.data?.points || [])
    const dates = [...new Set([...a.keys(), ...b.keys()])].sort()
    const latest = dates.filter(date => a.get(date) != null && b.get(date) != null).at(-1)
    const av = latest ? a.get(latest) : null, bv = latest ? b.get(latest) : null
    const disagreement = av != null && bv != null && Math.max(Math.abs(av), Math.abs(bv)) > 0 && Math.abs(av - bv) / Math.max(Math.abs(av), Math.abs(bv)) >= 0.2
    return { chart: dates.map(date => ({ date, left: a.get(date) ?? null, right: b.get(date) ?? null })), disagreement }
  }, [left.data, right.data, active, peer, check.status])
  if (left.loading || right.loading) return <LoadingState label="Loading source comparison…" />
  if (left.error || right.error) return <ErrorState message={left.error || right.error || 'Comparison unavailable'} />
  if (check.status === 'not_comparable') return <section className="space-y-3 rounded border border-edge p-4">
    <h3 className="font-semibold">Source comparison · separate definitions</h3>
    <p className="text-xs text-muted">Not plotted on one axis: {check.reasons.join('; ')}. Each chart uses its native observations; no resampling, conversion or source blending is implied.</p>
    {[
      {
        history:left.data,
        range:leftRange,
        setRange:setLeftRange
      },
      {
        history:right.data,
        range:rightRange,
        setRange:setRightRange
      }
    ].map(({history,range,setRange}) => history ? <div key={history.meta.id}>
      <h4>{history.meta.source} · {history.meta.frequency} · {history.meta.unit} · {history.meta.scope}</h4>
      <label>Range <select
        className="bg-ink p-2"
        value={range}
        onChange={e => setRange(e.target.value)}
      >
        {availableRanges(
          history.points,
          history.meta.frequency
        ).map(r => <option
          key={r}
          value={r}
        >
          {r === 'MAX' ? 'All' : r}
        </option>)}
      </select></label>
      <TimeSeriesChart
        data={withGaps(
          rangePoints(
            history.points,
            range
          ),
          history.meta.frequency
        ).map(({date,value}) => ({
          date,
          value
        }))}
        series={[{
          key:'value',
          name:history.meta.title,
          color:'#4cc9f0'
        }]}
        unit={history.meta.unit}
        height={260}
        numericTimeAxis
        lineType="linear"
      />
    </div> : null)}
  </section>
  if (!chart.length) return null
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-3">
    <div>
      <h3 className="font-semibold">Source comparison</h3>
      <p className="text-xs text-muted">Same geography, product, metric, scope and frequency · separate observations.{check.status === 'convertible' ? ` ${check.reasons[0]}.` : ''}</p>
    </div>
    {disagreement ? <p className="text-sm text-amber-300">Latest common month differs by at least 20%. Check each source definition and coverage.</p> : null}
    <label>Range <select
      className="bg-ink p-2"
      value={leftRange}
      onChange={e => setLeftRange(e.target.value)}
    >
      {availableRanges(
        [],
        active.frequency
      ).map(r => <option
        key={r}
        value={r}
      >
        {r === 'MAX' ? 'All' : r}
      </option>)}
    </select></label>
    <TimeSeriesChart
      data={rangePoints(
        chart.map(p => ({
          ...p,
          value:null
        })),
        leftRange
      )}
      series={[
        {
          key: 'left',
          name: active.source,
          color: '#f59e0b'
        },
        {
          key: 'right',
          name: peer.source,
          color: '#4cc9f0',
          dashed: true
        }
      ]}
      unit={check.unit || active.unit}
      height={300}
      lineType="linear"
      numericTimeAxis
    />
    {[
      active,
      peer
    ].map(series => <p
      key={series.id}
      className="text-xs text-muted"
    >{series.source}: {series.source_series_id} · {series.frequency} · latest {series.summary?.latest_date || '—'} ({series.summary?.latest_value ?? '—'} {series.unit}) · last sync {series.last_upstream_success_at || series.last_success_at || 'unknown'}</p>)}
  </section>
}
