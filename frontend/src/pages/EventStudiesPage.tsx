import { useMemo, useState } from 'react'
import { RowsChart, parseChartDash, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { ErrorState, LoadingState, NoData } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { Help, ContentPanel } from '../components/ContentPanel'
import { tabSources } from '../config/changeSources'
import {
  DEFAULT_FORM, EXCLUDED_LABEL, formatNumber, formatReaction, hasStatistics, histogram, POINT_LABEL, PRESETS, SAMPLE_LABEL,
  SAMPLE_STYLE, studyQuery, type StudyForm
} from '../lib/eventStudies'
import { formatMetricValue, formatZ, newYorkTime } from '../lib/events'
import type { StudyOptions, StudyResult, StudySummary } from '../types/eventStudies'
import { useApi } from '../hooks/useApi'
import { fetchJson } from '../lib/http.ts'

const API = '/api/events'
const field = 'rounded border border-edge bg-ink px-2 py-1 text-xs text-foreground focus:border-accent focus:outline-none'
const chip = 'rounded border px-2.5 py-1 text-xs'
const SERIES = '#4cc9f0'

function Select<T extends string>({ label, value, onChange, options, help }: {
  label: string;
  value: T;
  onChange: (v: T) => void;
  options: Array<[string, string]>;
  help?: string
}) {
  return <label className="flex flex-col gap-1 text-[11px] text-muted">
    <span>{label}{help ? <> <Help text={help} /></> : null}</span>
    <select className={field} value={value} onChange={e => onChange(e.target.value as T)}>
      {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
    </select>
  </label>
}

function Text({ label, value, onChange, placeholder, help, type = 'text', wide = false }: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  placeholder?: string;
  help?: string;
  type?: string;
  wide?: boolean
}) {
  return <label className={`flex flex-col gap-1 text-[11px] text-muted ${wide ? 'sm:col-span-2' : ''}`}>
    <span>{label}{help ? <> <Help text={help} /></> : null}</span>
    <input className={`${field} font-mono`} type={type} value={value} placeholder={placeholder} onChange={e => onChange(e.target.value)} />
  </label>
}

function Tile({ label, value, base, help }: { label: string; value: string; base?: string; help?: string }) {
  return <div className="rounded-lg border border-edge bg-ink p-3">
    <p className="text-[11px] text-muted">{label}{help ? <> <Help text={help} /></> : null}</p>
    <p className="mt-1 font-mono text-xl text-white">{value}</p>
    {base ? <p className="mt-1 text-[10px] text-muted">all releases: <span className="font-mono">{base}</span></p> : null}
  </div>
}

function Filters({ form, set, options, eventType, setEventType }: {
  form: StudyForm;
  set: (patch: Partial<StudyForm>) => void;
  options: StudyOptions;
  eventType: string;
  setEventType: (v: string) => void
}) {
  const instrument = options.instruments.find(i => i.instrument === form.instrument)
  const metric = options.metrics.find(m => m.metric === form.metric)
  return <div className="space-y-4">
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-[11px] text-muted">Presets</span>
      {PRESETS.map(p => <button key={p.label} className={`${chip} border-edge text-foreground hover:bg-hover`} onClick={() => set(p.form)}>{p.label}</button>)}
    </div>
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <Select label="Event" value={eventType} onChange={setEventType}
        options={options.types.filter(t => t.enabled || t.event_type === eventType).map(t => [t.event_type, t.title])}
        help="Event types with reactions enabled in config/event_reactions.json. API, OPEC, CPI, NFP and FOMC appear here once enabled." />
      <Select
        label="Market"
        value={form.instrument}
        onChange={v => set({
          instrument: v,
          measure: options.instruments.find(i => i.instrument === v)?.outright ? form.measure : 'change'
        })}
        options={options.instruments.map(i => [i.instrument, i.label])}
        help="Listed contracts valid at the release time: M1 = nearest delivery month still trading, M2 the next. Cracks use HO/RB of the same delivery month as CL M1; spreads only use minutes where every leg traded."
      />
      <Select
        label="Reaction horizon"
        value={form.horizon}
        onChange={v => set({ horizon: v })}
        options={options.horizons.map(h => [h.horizon, h.label])}
        help="Change from the last trade before the release (close of the bar ending at T0) to the close of the last bar ending at T+k, settlement or next-day settlement. Drift horizons measure T−k to T0."
      />
      <Select label="Measure" value={form.measure} onChange={v => set({ measure: v })}
        options={instrument?.outright ? [['change', 'Price change ($/bbl)'], ['pct', 'Percent change']] : [['change', 'Spread change ($/bbl)']]} />
      <Select
        label="Event metric"
        value={form.metric}
        onChange={v => set({ metric: v })}
        options={[
          [
            '',
            '—'
          ],
          ...options.metrics.map(m => [
            m.metric,
            `${m.label} (${m.with_consensus} with consensus)`
          ] as [string, string])
        ]}
        help="Metric used by the surprise filters and the driver correlation. Surprise = actual − hand-entered consensus; releases without consensus never count as zero surprise."
      />
      <Select
        label="Surprise sign"
        value={form.surprise}
        onChange={v => set({ surprise: v })}
        options={[
          [
            'any',
            'Any'
          ],
          [
            'negative',
            'Below consensus'
          ],
          [
            'positive',
            'Above consensus'
          ]
        ]}
      />
      <Select
        label="Surprise z-score bucket"
        value={form.z_bucket}
        onChange={v => set({ z_bucket: v })}
        options={[
          [
            '',
            'Any'
          ],
          ...options.z_buckets.map(b => [
            b.key,
            b.label
          ] as [string, string])
        ]}
        help={`Surprise divided by the standard deviation of earlier surprises (no look-ahead; needs 8 earlier surprises). ${metric ? `${metric.with_surprise_z} releases of this metric have a z-score.` : ''}`}
      />
      <Text
        label={`Min |surprise| ${metric ? `(${metric.units})` : ''}`}
        value={form.surprise_min}
        onChange={v => set({ surprise_min: v })}
        placeholder="e.g. 2"
      />
      <Text label="Days to front expiry ≥" value={form.min_days_to_expiry} onChange={v => set({ min_days_to_expiry: v })} placeholder="e.g. 3"
        help="Exclude releases when CL M1 was about to expire (thin, roll-driven trading)." />
      <Text
        wide
        label="Conditions on reported values"
        value={form.conditions}
        onChange={v => set({ conditions: v })}
        placeholder="crude.actual<=-5; gasoline.actual>0"
        help={`metric.field op value, separated by ; — fields: ${options.condition_fields.join(', ')}. Units are the metric's (million barrels for inventories). Works without consensus.`}
      />
      <Text label="From" type="date" value={form.date_from} onChange={v => set({ date_from: v })} />
      <Text label="To" type="date" value={form.date_to} onChange={v => set({ date_to: v })} />
      <Select
        label="Curve regime"
        value={form.curve}
        onChange={v => set({ curve: v })}
        options={[
          [
            'any',
            'Any'
          ],
          [
            'backwardation',
            'Backwardation (CL1 > CL2)'
          ],
          [
            'contango',
            'Contango (CL1 < CL2)'
          ]
        ]}
        help="From the CL1−CL2 spread just before each release."
      />
      <Select
        label="Crude inventories"
        value={form.inventory}
        onChange={v => set({ inventory: v })}
        options={[
          [
            'any',
            'Any'
          ],
          [
            'above_5y',
            'Above 5-year same-week average'
          ],
          [
            'below_5y',
            'Below 5-year same-week average'
          ]
        ]}
        help="Reported commercial crude level versus the average of the same week in up to 5 earlier years (at least 3); only earlier releases are used."
      />
      <Select
        label="Event time"
        value={form.timing}
        onChange={v => set({ timing: v })}
        options={[
          [
            'all',
            'All releases'
          ],
          [
            'verified',
            'Volume burst at T0 only'
          ]
        ]}
        help={`Historical release times come from the calendar rule. 'Verified' keeps releases where volume in the first minutes after T0 is at least ${options.thresholds.timing_min_volume_ratio}× the pre-release median.`}
      />
    </div>
  </div>
}

function MacroFilters({ form, set, options, eventType, setEventType }: Parameters<typeof Filters>[0]) {
  const hasConsensus = options.metrics.some(metric => metric.with_consensus > 0)
  return <>
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <Select label="Economic release" value={eventType} onChange={setEventType}
        options={options.types.filter(t => t.enabled && t.event_type !== 'eia_wpsr').map(t => [t.event_type, t.title])} />
      <Select label="Market" value={form.instrument} onChange={instrument => set({ instrument })}
        options={options.instruments.map(i => [i.instrument, i.label])} />
      <Select label="Reaction horizon" value={form.horizon} onChange={horizon => set({ horizon })}
        options={options.horizons.map(h => [h.horizon, h.label])} />
      <Text label="From" type="date" value={form.date_from} onChange={date_from => set({ date_from })} />
      <Text label="To" type="date" value={form.date_to} onChange={date_to => set({ date_to })} />
      {hasConsensus ? <Select label="Economic surprise" value={form.surprise} onChange={surprise => set({ surprise })}
        options={[['any', 'All releases'], ['negative', 'Below consensus'], ['positive', 'Above consensus']]} /> : null}
    </div>
    {!hasConsensus ? <p className="mt-3 text-xs text-muted">Surprise grouping requires a recorded pre-release consensus.</p> : null}
  </>
}

function Summary({ result }: { result: StudyResult }) {
  const s = result.summary, b = result.baseline, unit = result.unit
  const base = (x: StudySummary, key: 'median' | 'mean') => hasStatistics(x) ? formatReaction(x[key], unit) : undefined
  return <div className="space-y-3">
    <div className="flex flex-wrap items-center gap-2">
      <span className={`rounded border px-2 py-0.5 text-[11px] font-semibold ${SAMPLE_STYLE[s.sample]}`}>{SAMPLE_LABEL[s.sample]}</span>
      <span className="text-xs text-muted">{result.instrument_label} · {result.horizon_label} · minimum {result.thresholds.min_sample} events for statistics, {result.thresholds.warn_sample}+ to drop the warning</span>
    </div>
    <div className="grid gap-3 sm:grid-cols-3 xl:grid-cols-6">
      <Tile label="Sample size" value={String(s.n)} base={String(b.n)} help="Matched releases with a valid price at this horizon." />
      <Tile label="Median" value={hasStatistics(s) ? formatReaction(s.median, unit) : '—'} base={base(b, 'median')} />
      <Tile label="Average" value={hasStatistics(s) ? formatReaction(s.mean, unit) : '—'} base={base(b, 'mean')} />
      <Tile
        label="Positive reactions"
        value={hasStatistics(s) ? `${formatNumber(
          s.win_rate,
          0
        )}%` : '—'}
        base={hasStatistics(b) ? `${formatNumber(
          b.win_rate,
          0
        )}%` : undefined}
        help="Share of releases where the reaction was positive. Zero moves count as not up."
      />
      <Tile label="Negative reactions" value={hasStatistics(s) ? `${formatNumber(100 * (s.n - (s.wins ?? 0) - (s.zero ?? 0)) / s.n, 0)}%` : '—'} />
      <Tile label="Std deviation" value={hasStatistics(s) ? formatReaction(s.std, unit).replace(/^[+−]/, '') : '—'} />
    </div>
    {result.volatility ? <p className="text-xs text-muted">
      Median realized volatility · {hasStatistics(result.volatility) ? `${formatNumber(result.volatility.median)}%` : '—'} · n={result.volatility.n}
      {' '}<Help text="Square root of the sum of squared returns across completed bars in the reaction window. Missing bars exclude that release from this statistic." />
    </p> : null}
    {result.driver ? <p className="text-[11px] text-muted">Driver: {result.driver.metric} {result.driver.field === 'surprise_abs' ? 'surprise' : 'reported value'} vs reaction · correlation {formatNumber(result.driver.r)} · slope {formatNumber(
      result.driver.slope,
      4
    )} per unit · n={result.driver.n}
      {result.driver.n < result.thresholds.warn_sample ? <span className="text-amber"> (small sample)</span> : null}</p> : null}
  </div>
}

function Distribution({ result }: { result: StudyResult }) {
  const values = result.distribution ?? result.events.map(e => e.value).filter((v): v is number => v != null)
  const bins = useMemo(() => histogram(values), [values])
  const p = result.summary.percentiles
  return <div className="space-y-3">
    {p && hasStatistics(result.summary) ? <div className="overflow-x-auto"><table className="w-full min-w-[520px] text-xs">
      <thead className="text-muted">
        <tr>
          {[
            'min',
            'p5',
            'p10',
            'p25',
            'p50',
            'p75',
            'p90',
            'p95',
            'max'
          ].map(k => <th
            key={k}
            className="px-2 py-1 text-right font-medium"
          >
            {k}
          </th>)}
        </tr>
      </thead>
      <tbody><tr className="border-t border-edge/60">{[result.summary.min, p.p5, p.p10, p.p25, p.p50, p.p75, p.p90, p.p95, result.summary.max].map((v, i) =>
        <td key={i} className="px-2 py-1.5 text-right font-mono text-foreground">{formatReaction(v, result.unit)}</td>)}</tr></tbody>
    </table></div> : <p className="text-xs text-amber">Percentiles are withheld below {result.thresholds.min_sample} events.</p>}
    {bins.length ? <div className="h-48" role="img" aria-label="Histogram of individual reactions">
      <RowsChart
        rows={bins}
        height={'100%'}
        x={{ kind: 'category', value: 'mid', tick: v => formatReaction(Number(v), result.unit).replace(' $/bbl', '') }}
        legend={false}
        vertical={[
          {
            at: bins.reduce((a, b) => (Math.abs(b.mid) < Math.abs(a.mid) ? b : a)).mid,
            color: 'rgb(var(--color-muted))',
            dash: parseChartDash('3 3'),
            label: '',
          },
        ]}
        series={[{ id: 'count', value: 'count', label: 'count', kind: 'bar' as const, color: SERIES, barRadius: [4, 4, 0, 0] }]}
        tooltip={(row, label, entries) => (
          <ChartRowTooltip
            row={row}
            label={label}
            entries={entries}
            format={v => [String(v), 'releases']}
            formatLabel={(_, items) => {
              const d = items?.[0]?.payload as
                | {
                    from: number
                    to: number
                  }
                | undefined
              return d ? `${formatReaction(d.from, result.unit)} to ${formatReaction(d.to, result.unit)}` : ''
            }}
          />
        )}
      />
    </div> : null}
  </div>
}

function PathChart({ result, event }: { result: StudyResult; event?: StudyResult['events'][number] }) {
  const chart = event?.chart && new Map(event.chart.map(p => [p.point, p.value]))
  const path = chart ? result.path.map(p => ({ ...p, n: chart.get(p.point) == null ? 0 : 1,
    median: chart.get(p.point) ?? null, mean: null, p25: null, p75: null })) : result.path
  const data = path.map(p => ({ ...p, label: POINT_LABEL[p.point] ?? p.point, band: p.p25 != null && p.p75 != null ? [p.p25, p.p75] : null }))
  if (!data.some(d => d.median != null)) return <NoData label="No reaction path for these filters." />
  return <div
    className="h-72"
    role="img"
    aria-label={event ? `${result.instrument_label} reaction on ${event.release_date}` : `Median ${result.instrument_label} reaction path with interquartile band`}
  >
    <RowsChart
      rows={data}
      height={'100%'}
      x={{ kind: 'category', value: 'label' }}
      formatAxis={{ left: v => formatNumber(v, result.unit === '%' ? 2 : 2) }}
      legend={false}
      references={[{ value: 0, color: 'rgb(var(--color-muted))', label: '' }]}
      vertical={[{ at: 'T0', color: 'rgb(var(--color-muted))', dash: parseChartDash('3 3'), label: '' }]}
      series={[
        { id: 'band', value: 'band', label: 'band', kind: 'area' as const, fill: SERIES, fillOpacity: 0.15 },
        {
          id: 'median',
          value: 'median',
          label: 'median',
          color: SERIES,
          width: 2,
          dots: { radius: 4, fill: SERIES, stroke: 'rgb(var(--color-panel))', width: 2 },
        },
        { id: 'mean', value: 'mean', label: 'mean', color: 'rgb(var(--color-muted))', width: 1.5, dash: parseChartDash('4 3') },
      ]}
      tooltip={(row, label, entries) => (
        <ChartRowTooltip
          row={row}
          label={label}
          entries={entries}
          format={(value, name) => [
            Array.isArray(value)
              ? `${formatReaction(value[0] as number, result.unit)} to ${formatReaction(value[1] as number, result.unit)}`
              : formatReaction(value as number, result.unit),
            name === 'band' ? 'Middle 50%' : name === 'median' ? 'Median' : 'Average',
          ]}
          formatLabel={(label, items) => `${label} · n=${(items?.[0]?.payload as { n?: number } | undefined)?.n ?? 0}`}
        />
      )}
    />
  </div>
}

function Grid({ result, options }: { result: StudyResult; options: StudyOptions }) {
  const horizons = options.horizons.filter(h => result.grid.some(cell => cell.horizon === h.horizon))
  return <div className="overflow-x-auto">
    <table className="w-full min-w-[860px] text-xs">
      <thead className="text-muted">
        <tr>
          <th className="py-1 pr-2 text-left font-medium">Market</th>
          {horizons.map(h => <th
            key={h.horizon}
            className="px-2 text-right font-medium"
          >
            {h.label}
          </th>)}
        </tr>
      </thead>
      <tbody>
        {options.instruments.map(i => <tr
          key={i.instrument}
          className={`border-t border-edge/60 ${i.instrument === result.query.instrument ? 'bg-white/[0.03]' : ''}`}
        >
        <td className="py-1.5 pr-2 text-foreground">{i.label}</td>
        {horizons.map(h => {
          const c = result.grid.find(g => g.instrument === i.instrument && g.horizon === h.horizon)
          const market = c?.paired?.market ?? c
          const reference = c?.paired?.reference
          if (!c || !market || market.sample === 'none' || market.sample === 'insufficient') {
            return <td key={h.horizon} className="px-2 text-right text-muted">{market ? `n=${market.n}` : '—'}</td>
          }
          return <td
              key={h.horizon}
              className="px-2 text-right font-mono"
              title={`Mean ${formatReaction(
                market.mean,
                c.unit
              )} · std ${formatReaction(
                market.std,
                c.unit
              )}`}
            >
            <span className="text-foreground">{formatReaction(market.median, c.unit)}</span>
            <div className="text-[10px] text-muted">{formatNumber(
                market.win_rate,
                0
              )}% up · t {formatNumber(
                market.t_stat,
                1
              )} · <span className={market.sample === 'small' ? 'text-amber' : undefined}>n={market.n}</span></div>
            {reference ? <div className="text-[10px] text-muted" title={`${result.instrument_label} on these same releases`}>
              vs {formatReaction(reference.median, result.unit)} · {formatNumber(reference.win_rate, 0)}% up
            </div> : null}
          </td>
        })}
      </tr>)}
      </tbody>
    </table>
  </div>
}

function Events({ result, options, select }: { result: StudyResult; options: StudyOptions; select: (id: string) => void }) {
  const macro = result.events.some(e => e.release_date)
  const metricNames = Object.keys(result.events[0]?.metrics ?? {})
  const metricCfg = (name: string) => options.metrics.find(m => m.metric === name)
  const short = (name: string) => metricCfg(name)?.label.replace(/ \(.*\)$/, '').replace(' inventories', '') ?? name
  return <div className="overflow-x-auto">
    <table className="w-full min-w-[960px] text-xs">
      <thead className="text-muted"><tr>
        <th className="py-1 pr-2 text-left font-medium">{macro ? 'Release date' : 'Week ending'}</th>
        <th className="px-2 text-left font-medium">{macro ? 'Publication time (ET)' : 'Released (T0)'}</th>
        <th className="px-2 text-left font-medium">Contracts</th>
        {metricNames.map(n => <th
          key={n}
          className="px-2 text-right font-medium"
        >
          {short(n)}
          <div className="text-[10px] font-normal">actual · surprise</div>
        </th>)}
        <th className="px-2 text-right font-medium">Ref price</th>
        <th className="px-2 text-right font-medium">{result.horizon_label}</th>
        {macro ? <th className="pl-2 text-left font-medium">Release context</th> : <>
          <th className="px-2 text-right font-medium">+60m</th><th className="pl-2 text-right font-medium">Settle</th>
        </>}
      </tr></thead>
      <tbody>{result.events.map(e => <tr key={e.event_id} className="border-t border-edge/60">
        <td className="py-1.5 pr-2 font-mono text-foreground">
          <button
            type="button"
            className="text-accent-text hover:underline"
            onClick={() => select(e.event_id)}
          >
            {e.reference_period}
          </button>
        </td>
        <td className="px-2 text-muted">
          {e.anchor_basis === 'release_date' ? 'Date only' : newYorkTime(e.anchor_at)}
          {e.timing_ratio != null && e.timing_ratio < options.thresholds.timing_min_volume_ratio
          ? <span
              className="ml-1 text-amber"
              title={`Volume after T0 only ${e.timing_ratio}× the pre-release median: release time may be wrong`}
            >⚠</span> : null}
        </td>
        <td
          className="px-2 font-mono text-muted"
          title={e.front_days_to_expiry != null ? `${e.front_days_to_expiry.toFixed(1)} days to front expiry` : ''}
        >
          {e.legs.join(' / ')}
        </td>
        {metricNames.map(n => {
          const m = e.metrics[n], cfg = metricCfg(n)
          return <td
            key={n}
            className="px-2 text-right font-mono"
          >
            {macro ? (m?.actual == null ? '—' : `${formatNumber(
              m.actual,
              3
            )} ${e.actual_unit ?? ''}`) : cfg ? formatMetricValue(
              m?.actual,
              cfg
            ) : m?.actual ?? '—'}
            {macro && m?.actual_quality ? <div className="text-[10px] text-muted">{m.actual_quality}</div> : null}
            <div className="text-[10px] text-muted">
              {m?.surprise_abs == null ? 'no consensus' : `${cfg ? formatMetricValue(
                m.surprise_abs,
                cfg,
                true
              ) : m.surprise_abs}${m.surprise_z != null ? ` · ${formatZ(m.surprise_z)}` : ''}`}
            </div>
          </td>
        })}
        <td className="px-2 text-right font-mono text-subtle">{formatNumber(e.ref_price, 2)}</td>
        <td className="px-2 text-right font-mono text-foreground">
          {formatReaction(
            e.value,
            result.unit
          )}
          {e.stale_minutes ? <div className="text-[10px] text-amber">{e.stale_minutes} min stale</div> : null}
          {e.value == null && e.point_status ? <div className="text-[10px] text-muted">
            {e.point_status === 'non_positive_price' ? 'Percentage reaction requires positive prices' : e.point_status}
          </div> : null}
        </td>
        {macro ? <td className="pl-2 text-muted">
          {e.source_url ? <a href={e.source_url} className="text-accent-text hover:underline" target="_blank" rel="noreferrer">Source</a> : null}
          {e.source ? <div>{e.source}</div> : null}
          {e.volatility != null ? <div>Realized volatility · {formatNumber(e.volatility)}%</div> : null}
          {e.overlaps?.length ? <div>Other releases · {e.overlaps.join(', ')}</div> : null}
        </td> : <>
          <td className="px-2 text-right font-mono text-subtle">{formatReaction(e.horizons['t+60'], result.unit)}</td>
          <td className="pl-2 text-right font-mono text-subtle">{formatReaction(e.horizons.settle, result.unit)}</td>
        </>}
      </tr>)}</tbody>
    </table>
  </div>
}

const MACRO_FORM: StudyForm = { ...DEFAULT_FORM, horizon: 'd0', measure: 'pct', metric: 'release' }

export function EventStudiesPage({ macro = false }: { macro?: boolean }) {
  const initial = macro ? MACRO_FORM : DEFAULT_FORM
  const sources = macro ? ['macro_calendar', 'pricing', 'publisher_vintages'] : tabSources['/event-studies']
  const [selectedId, select] = useState('')
  const [form, setForm] = useState<StudyForm>(initial)
  const [eventType, setEventType] = useState(macro ? 'us-cpi' : 'eia_wpsr')
  const set = (patch: Partial<StudyForm>) => setForm(f => ({ ...f, ...patch }))
  const changeEventType = (type: string) => {
    setEventType(type)
    setForm(f => ({
      ...initial,
      instrument: f.instrument,
      horizon: f.horizon,
      measure: f.measure,
      date_from: f.date_from,
      date_to: f.date_to
    }))
  }

  const { data: options, error } = useApi(signal =>
    fetchJson<StudyOptions>(`${API}/study-options?type=${encodeURIComponent(eventType)}`, { cache: 'no-store', signal }), [eventType])
  const query = studyQuery(form, eventType).toString()
  const { data: result, error: studyError, loading } = useApi<StudyResult>(signal => new Promise((resolve, reject) => {
    const cancel = () => {
      window.clearTimeout(timer)
      reject(signal.reason)
    }
    const timer = window.setTimeout(() => {
      signal.removeEventListener('abort', cancel)
      fetchJson<StudyResult>(`${API}/study?${query}`, { cache: 'no-store', signal }).then(resolve, reject)
    }, 300)
    signal.addEventListener('abort', cancel, { once: true })
  }), [query])

  const coverage = macro ? result?.coverage : options?.coverage[form.instrument]
  const focused = result?.events.find(event => event.event_id === selectedId)
  const currentOptions = options?.event_type === eventType ? options : null
  return <div className="space-y-5">
    <PageHeader eyebrow={macro ? 'Macro' : 'Event studies'} title={macro ? 'Economic release impact on markets' : 'How markets react to releases'}
      subtitle={macro
        ? 'Compare historical reactions around economic releases and rate decisions. Intraday windows require a publisher-confirmed release time and completed bars.'
        : 'Explore intraday and settlement reactions around the EIA Weekly Petroleum Status Report using listed futures contracts.'} />
    {error ? <ErrorState message={error} /> : null}
    {!currentOptions && !error ? <LoadingState label="Loading event studies…" /> : null}
    {currentOptions ? <>
      <ContentPanel sources={sources} title="Study" subtitle={macro
        ? 'Daily windows use session closes. They can include other releases and market moves. Coverage varies by market and horizon.'
        : coverage?.first ? `${coverage.statuses.ok ?? 0} releases with reactions, ${coverage.first} to ${coverage.last}.` : 'No reactions computed yet.'}>
        {macro
          ? <MacroFilters form={form} set={set} options={currentOptions} eventType={eventType} setEventType={changeEventType} />
          : <Filters form={form} set={set} options={currentOptions} eventType={eventType} setEventType={changeEventType} />}
      </ContentPanel>
      {studyError ? <ErrorState message={studyError} /> : null}
      {loading ? <LoadingState compact label="Loading study results…" /> : null}
      {result ? <div className="space-y-5">
        {result.methodology ? <p className="text-xs text-muted">{result.methodology}</p> : null}
        {result.warnings.length ? <div className="rounded-lg border border-amber/40 bg-amber/5 p-3 text-xs text-amber">
          <ul className="list-disc space-y-1 pl-4">
            {result.warnings.map(w => <li key={w}>
              {w}
            </li>)}
          </ul>
        </div> : null}
        <ContentPanel
          sources={sources}
          title="Result"
          subtitle={`${result.matched} releases matched${Object.keys(result.excluded).length ? ` · excluded: ${Object.entries(result.excluded).map(([k, n]) => `${n} ${EXCLUDED_LABEL[k] ?? k}`).join(', ')}` : ''}`}
        >
          <Summary result={result} />
          {macro && coverage ? <p className="mt-3 text-xs text-muted">
            {coverage.events} calendar releases · {coverage.statuses.ok ?? 0} with a reference price
            {coverage.first ? ` · ${coverage.first} to ${coverage.last}` : ''}
            {Object.entries(coverage.statuses).filter(([key]) => key !== 'ok').map(([key, count]) => ` · ${count} ${key.replaceAll('_', ' ')}`)}
          </p> : null}
        </ContentPanel>
        <div className="grid gap-5 xl:grid-cols-2">
          <ContentPanel
            sources={sources}
            title="Reaction path"
            subtitle="Median (line), average (dashed) and middle 50% (band) of the change versus the pre-release price, at each point."
          >
            <PathChart result={result} />
          </ContentPanel>
          <ContentPanel sources={sources} title="Distribution" subtitle={`Individual reactions at ${result.horizon_label}.`}>
            {result.summary.n ? <Distribution result={result} /> : <NoData label="No reactions to show." />}
          </ContentPanel>
        </div>
        <ContentPanel
          sources={sources}
          title="Matched market reactions"
          subtitle={`Each market is paired with ${result.instrument_label} at the same horizon. The comparison uses releases with valid prices for both. The ${result.instrument_label} row shows its full sample at each horizon.`}
        >
          <Grid result={result} options={currentOptions} />
        </ContentPanel>
        {focused ? <ContentPanel sources={sources} title={`Reaction on ${focused.reference_period}`}>
          <PathChart result={result} event={focused} />
        </ContentPanel> : null}
        <ContentPanel
          sources={sources}
          title="Individual releases"
          subtitle={`${result.events.length} of ${result.matched} matched releases, newest first. ${macro ? 'Select a release to chart its reaction.' : 'Changes are versus the last trade before T0.'}`}
        >
          {result.events.length ? <Events result={result} options={currentOptions} select={select} /> : <NoData label="No releases match." />}
        </ContentPanel>
      </div> : null}
    </> : null}
  </div>
}
