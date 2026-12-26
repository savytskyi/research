import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useApi } from '../hooks/useApi'
import { LoadingState, ErrorState } from './LoadingState'
import { TimeSeriesChart } from './TimeSeriesChart'
import { RangeControl } from './Controls'
import { StatsStrip, type StatItem } from './StatsStrip'
import { DataFreshness } from './DataFreshness'
import { filterRange, type RangeKey } from '../../shared/lib/stats'
import { BASIS_GROUPS, historyRows, levelSentence, multiple, ordinal, pickVariant, seasonalRows, signed, timingBadge } from '../lib/dieselCrack'
import type { DieselCrack as DieselCrackData, DieselCrackChange, DieselCrackLeg, DieselCrackVariant } from '../types/pricing'
import { fetchJson } from '../lib/http.ts'

const panel = 'rounded-xl border border-edge bg-panel p-5 space-y-4'
const selectStyle = 'min-w-0 max-w-full rounded border border-edge bg-ink p-2 text-sm'
const chip = 'inline-block rounded border px-2 py-0.5 text-[11px]'

async function load(signal?: AbortSignal): Promise<DieselCrackData> {
  return fetchJson<DieselCrackData>('/api/pricing?curve=diesel_crack', { cache: 'no-store', signal, failure: 'Diesel crack data unavailable' })
}

const tone = (value: number | null | undefined): StatItem['tone'] => value == null || Math.abs(value) < 0.005 ? 'neutral' : value > 0 ? 'positive' : 'negative'

function changeItem(change: DieselCrackChange | undefined): StatItem {
  if (!change) return { label: 'Change', value: '—' }
  if (change.value == null) return { label: `${change.label} change`, value: '—', detail: change.reason ?? undefined }
  return {
    label: `${change.label} change`, value: `${signed(change.value)} $/bbl`, tone: tone(change.value),
    detail: `vs ${change.baselineDate}: diesel ${signed(change.product)}, crude ${signed(change.crude)}${change.roll ? ' · contracts rolled' : ''}`,
  }
}

function statItems(variant: DieselCrackVariant): StatItem[] {
  const s = variant.summary
  const position = variant.seasonal.position
  const latest = s.latest
  return [
    { label: 'Crack', value: latest ? `$${latest.value.toFixed(2)}` : '—', detail: latest ? `${latest.date} · USD/bbl` : variant.reason ?? undefined },
    changeItem(s.changes?.[0]),
    changeItem(s.changes?.[1]),
    {
      label: '5Y median',
      value: s.median5y != null ? `$${s.median5y.toFixed(2)}` : '—',
      detail: s.median5y != null ? `p10 ${s.p10_5y!.toFixed(1)} · p90 ${s.p90_5y!.toFixed(1)} · n=${s.sampleCount5y}` : s.reason5y
    },
    {
      label: 'vs 5Y median',
      value: s.deviation5y != null ? `${signed(s.deviation5y)}` : '—',
      tone: tone(s.deviation5y),
      detail: s.deviation5y != null ? `${multiple(s.ratioToMedian5y)} median · z ${s.zscore5y?.toFixed(1) ?? '—'}${s.ratioToNormal != null ? ` · ${multiple(s.ratioToNormal)} 2015–19` : ''}` : undefined
    },
    {
      label: '5Y percentile',
      value: s.percentile5y != null ? ordinal(s.percentile5y) : '—',
      detail: s.percentile5y != null ? `trailing 1,826 days` : s.reason5y
    },
    {
      label: 'Seasonal (week)',
      value: position ? `${signed(position.deviation)}` : '—',
      detail: position ? `W${position.week} vs 5Y median ${position.median.toFixed(1)}; ${position.band} range ${position.min.toFixed(1)}–${position.max.toFixed(1)}` : variant.seasonal.reason ?? undefined
    },
  ]
}

function LegRow({ name, label, leg }: { name: string; label: string; leg: DieselCrackLeg | undefined }) {
  return <tr className="border-t border-edge">
    <td className="py-1 pr-3">{name}</td><td className="pr-3">{label}</td>
    <td className="pr-3 font-mono">{leg?.code ?? '—'}</td><td className="pr-3">{leg?.deliveryMonth ?? 'Spot'}</td>
    <td className="pr-3 font-mono">{leg ? `${leg.price.toFixed(leg.unit === 'USD/gallon' ? 4 : 2)} ${leg.unit}` : '—'}</td>
    <td className="pr-3 font-mono">{leg ? leg.priceBbl.toFixed(2) : '—'}</td><td>{leg?.observed ?? '—'}</td>
  </tr>
}

function Comparison({ variants, selected, onSelect }: { variants: DieselCrackVariant[]; selected: string; onSelect: (id: string) => void }) {
  return <div className="overflow-x-auto"><table className="w-full text-left text-xs">
    <caption className="pb-1 text-left text-[11px] text-muted">All definitions side by side. Each row is its own series; rows are never joined or substituted for one another.</caption>
    <thead>
      <tr className="text-muted">
        <th className="pr-3">Definition</th>
        <th className="pr-3">Basis</th>
        <th className="pr-3">Latest</th>
        <th className="pr-3">Crack</th>
        <th className="pr-3">1W</th>
        <th className="pr-3">1M</th>
        <th className="pr-3">5Y pct</th>
        <th className="pr-3">Legs</th>
        <th>Status</th>
      </tr>
    </thead>
    <tbody>{variants.map(v => {
      const s = v.summary
      return <tr key={v.id} className={`border-t border-edge ${v.id === selected ? 'bg-ink' : ''}`}>
        <td className="py-1 pr-3"><button type="button" className="text-left underline decoration-dotted" onClick={() => onSelect(v.id)}>{v.name}</button></td>
        <td className="pr-3">{v.proxy ? 'Futures proxy' : 'Physical spot'}</td>
        <td className="pr-3">{v.latestDate ?? '—'}</td>
        <td className="pr-3 font-mono">{s.latest ? s.latest.value.toFixed(2) : '—'}</td>
        <td className="pr-3 font-mono">{signed(s.changes?.[0]?.value)}</td>
        <td className="pr-3 font-mono">{signed(s.changes?.[1]?.value)}</td>
        <td className="pr-3 font-mono">{s.percentile5y != null ? ordinal(s.percentile5y) : '—'}</td>
        <td className="pr-3 font-mono">{s.latest ? `${v.basis === 'spot' ? 'NYH ULSD' : s.latest.product.code} / ${s.latest.crude.code}` : '—'}</td>
        <td>{v.status}</td>
      </tr>
    })}</tbody>
  </table></div>
}

export function DieselCrack() {
  const loaded = useApi(load)
  const [params] = useSearchParams()
  const [chosen, setChosen] = useState<string | null>(null)
  const [range, setRange] = useState<RangeKey>('5Y')
  if (loaded.loading) return <section className={panel}><LoadingState label="Loading diesel crack…" /></section>
  if (loaded.error || !loaded.data) return <section className={panel}><ErrorState message={loaded.error || 'Diesel crack data unavailable'} /></section>
  const data = loaded.data
  const variant = pickVariant(data.variants, chosen ?? params.get('crack'), data.primary)
  if (!variant) return <section className={panel}><ErrorState message={data.unavailable[0]?.reason || 'Diesel crack data unavailable'} /></section>
  const badge = timingBadge(variant)
  const latest = variant.summary.latest
  const rows = filterRange(historyRows(variant.points), range)
  const season = seasonalRows(variant.seasonal)
  return <section id="diesel-crack" className={panel} aria-labelledby="diesel-crack-title">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 id="diesel-crack-title" className="font-semibold">Diesel crack spread</h2>
      <DataFreshness sources={['pricing', 'ibkr_futures', 'ibkr_futures_history']} />
    </div>
    <p className="text-sm text-muted">Diesel against crude in USD per barrel, independent of the outright crude level. {data.formula}</p>
    <div className="flex flex-wrap items-center gap-2">
      <select aria-label="Diesel crack definition" className={selectStyle} value={variant.id} onChange={event => setChosen(event.target.value)}>
        {BASIS_GROUPS.map(group => {
          const items = data.variants.filter(v => v.basis === group.basis)
          return items.length ? <optgroup
            key={group.basis}
            label={group.label}
          >
            {items.map(v => <option
              key={v.id}
              value={v.id}
            >{v.name} · {v.status}</option>)}
          </optgroup> : null
        })}
      </select>
      {variant.proxy
        ? <span className={`${chip} border-amber-400/50 text-amber-300`}>Futures proxy, not the physical NY Harbor diesel crack</span>
        : <span className={`${chip} border-emerald-400/40 text-emerald-300`}>Physical spot</span>}
      <span className={`${chip} ${badge.caution ? 'border-amber-400/50 text-amber-300' : 'border-edge text-muted'}`}>{badge.label}</span>
      <span className={`${chip} border-edge ${variant.status === 'current' ? 'text-muted' : 'text-amber-300'}`}>{variant.status.toUpperCase()}</span>
    </div>
    <p className="text-sm">{levelSentence(variant.summary)}</p>
    <p className="text-xs text-muted">{variant.description}</p>
    <StatsStrip items={statItems(variant)} columns="grid-cols-2 sm:grid-cols-4 lg:grid-cols-7" />
    <div className="overflow-x-auto"><table className="w-full text-left text-xs">
      <caption className="pb-1 text-left text-[11px] text-muted">Legs of the latest observation{latest && latest.sameMonth === false ? ' · delivery months differ' : ''}</caption>
      <thead>
        <tr className="text-muted">
          <th className="pr-3">Leg</th>
          <th className="pr-3">Instrument</th>
          <th className="pr-3">Code</th>
          <th className="pr-3">Delivery</th>
          <th className="pr-3">Price</th>
          <th className="pr-3">USD/bbl</th>
          <th>Observed</th>
        </tr>
      </thead>
      <tbody>
        <LegRow name="Diesel" label={variant.productLabel} leg={latest?.product} />
        <LegRow name={variant.benchmark} label={variant.crudeLabel} leg={latest?.crude} />
      </tbody>
    </table></div>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h3 className="text-sm font-semibold">Crack, outright diesel and {variant.benchmark}</h3>
      <RangeControl value={range} onChange={setRange} />
    </div>
    <TimeSeriesChart
      data={rows}
      unit="USD/barrel"
      height={360}
      lineType="linear"
      zeroLine
      showBrush={range === 'All'}
      numericTimeAxis={rows.length < 120}
      series={[
      { key: 'value', name: 'Crack', color: '#4cc9f0' },
      { key: 'diesel', name: 'Diesel × 42', color: '#f59e0b' },
      { key: 'crude', name: variant.benchmark, color: '#a78bfa' },
    ]}
    />
    {variant.points.some(p => p.roll) && <p className="text-xs text-amber-300">Futures legs roll to the next contract on {variant.points.filter(p => p.roll).map(p => p.date).join(', ')}; levels across a roll are different contracts.</p>}
    <h3 className="text-sm font-semibold">Seasonal range (week of year)</h3>
    {variant.seasonal.reason
      ? <p className="text-sm text-muted">Seasonal range unavailable: {variant.seasonal.reason}.</p>
      : <TimeSeriesChart data={season} unit="USD/barrel" height={320} lineType="linear" xLabelMode="category" zeroLine series={[
          { key: 'range', name: `${variant.seasonal.years[0]}–${variant.seasonal.years.at(-1)} range`, color: '#64748b', type: 'area', fillOpacity: 0.25 },
          { key: 'median', name: '5Y median', color: '#94a3b8', dashed: true },
          { key: 'previous', name: String(variant.seasonal.previousYear), color: '#60a5fa' },
          { key: 'current', name: String(variant.seasonal.currentYear), color: '#34d399' },
        ]} />}
    <Comparison variants={data.variants} selected={variant.id} onSelect={setChosen} />
    <details className="text-xs text-muted">
      <summary className="cursor-pointer">Definitions, timing and limitations</summary>
      <div className="mt-2 space-y-1">
        <p>{data.notes.gross}</p>
        <p>{data.notes.stats}</p>
        <p>{data.notes.changes}</p>
        <p>{data.notes.seasonal}</p>
        <p>Timing: spot variants pair same-date daily assessments only; futures variants pair legs of the same settlement session
          (or the same bar session) and never mix settlements, bar closes and live quotes. Missing legs are not filled.</p>
        <p>Source: {variant.source}.</p>
        <p className="pt-1 font-semibold text-subtle">Data not available here</p>
        <ul className="list-disc pl-5">
          {data.unavailable.map(item => <li key={item.dataset}><b>
            {item.dataset}
          </b>: {item.reason} Options: {item.options}</li>)}
        </ul>
      </div>
    </details>
  </section>
}
