import { storePreference } from '../lib/browserPreferences.ts'
// Shared chart system: three linked examples on real data and a minimal chart builder. The builder edits a
// ChartConfig, previews it with the same ConfiguredChart every page can place, saves it in this browser, and copies a
// link that reopens it (?c=…). See src/charts/README.md.

import { useEffect, useMemo, useState } from 'react'
import { Link, useHref, useSearchParams } from 'react-router-dom'
import { PageHeader } from '../components/PageHeader'
import { TRANSFORMS, type Transform } from '@savytskyi/charts/core/align'
import { CHART_CONFIG_VERSION, decodeChartConfig, encodeChartConfig, parseChartConfig, SINGLE_DATASET_KINDS, type Axis, type ChartConfig, type ChartKind, type SeriesConfig, type SeriesStyle } from '@savytskyi/charts/core/config'
import { loadSaved, newChartId, removeChart, saveChart } from '@savytskyi/charts/core/store'
import { ConfiguredChart } from '../charts/components/ConfiguredChart'
import type { DatasetDescriptor } from '../charts/data/adapters.ts'
import { searchAll } from '../charts/data/sources.ts'
import { ChartSyncContext, ChartSyncGroup } from '@savytskyi/charts/sync'

// Energy catalog IDs (EIA): Cushing, OK crude oil stocks (weekly) and Cushing WTI spot (daily).
const CUSHING_STOCKS = 'energy:67222db5c4c84de18fc9305f092347e4'
const WTI_SPOT = 'energy:045016fb48d201b45bd153f37b1ab1e8'

export const EXAMPLES: ChartConfig[] = [
  {
    version: CHART_CONFIG_VERSION, id: 'example-wti-cushing', title: 'WTI front month vs Cushing stocks', kind: 'timeseries', range: '1Y',
    series: [
      { dataset: 'futures:CL:1d', field: 'close', label: 'CL front month close (IBKR last trade)', axis: 'left' },
      { dataset: WTI_SPOT, label: 'WTI Cushing spot (EIA)', axis: 'left', dashed: true },
      { dataset: CUSHING_STOCKS, label: 'Cushing crude stocks (EIA weekly)', axis: 'right', style: 'area' },
    ],
  },
  {
    version: CHART_CONFIG_VERSION,
    id: 'example-cl-candles',
    title: 'CL front month · daily candles and volume',
    kind: 'ohlcv',
    range: 'MAX',
    priceScale: 'linear',
    series: [{ dataset: 'futures:CL:1d' }]
  },
  {
    version: CHART_CONFIG_VERSION, id: 'example-cushing-heatmap', title: 'Cushing stocks · month-end level by year', kind: 'heatmap', range: 'MAX',
    series: [{ dataset: CUSHING_STOCKS }], matrix: { layout: 'year-month', aggregate: 'last' },
  },
]

const browserStorage = typeof window !== 'undefined'
  ? { getItem: (key: string) => window.localStorage.getItem(key), setItem: storePreference }
  : { getItem: () => null, setItem: () => {} }

function blank(): ChartConfig {
  return { version: CHART_CONFIG_VERSION, id: newChartId(), title: 'New chart', kind: 'timeseries', range: 'MAX', series: [] }
}

export function ChartsPage() {
  const [params] = useSearchParams()
  const chartPath = useHref('/charts')
  const examples = useMemo(() => new ChartSyncGroup(), [])
  // The builder previews one chart at a time: calendar spacing, so a candlestick preview behaves as standalone.
  const linked = useMemo(() => new ChartSyncGroup({ spacing: 'calendar' }), [])
  const fromLink = params.get('c') ? decodeChartConfig(params.get('c')!) : null
  const [draft, setDraft] = useState<ChartConfig>(() => (fromLink?.ok ? fromLink.config : blank()))
  const [saved, setSaved] = useState(() => loadSaved(browserStorage))
  const [message, setMessage] = useState<string | null>(fromLink && !fromLink.ok ? fromLink.errors.join('; ') : null)
  const [shareUrl, setShareUrl] = useState<string | null>(null)
  const valid = parseChartConfig(draft)

  const save = () => {
    if (!valid.ok) return
    setSaved(saveChart(browserStorage, valid.config))
    setMessage(`Saved “${valid.config.title}” in this browser.`)
  }
  const copyLink = async () => {
    if (!valid.ok) return
    const url = new URL(chartPath, window.location.origin)
    url.searchParams.set('c', encodeChartConfig(valid.config))
    try {
      await navigator.clipboard.writeText(url.href)
      setShareUrl(null)
      setMessage('Link copied.')
    } catch {
      setShareUrl(url.href)
      setMessage('Select and copy the chart link.')
    }
  }

  return <div className="space-y-5">
    <PageHeader
      eyebrow="Research tools"
      title="Charts"
      subtitle="Shared chart system: any dataset, one implementation per chart type. Charts in a group share their crosshair and zoom."
    />
    <p className="text-xs text-muted">Every chart type on real and labelled synthetic data: <Link
      to="/charts/gallery"
      className="text-accent-text hover:underline"
    >chart gallery</Link>.</p>

    <section className="space-y-3" aria-label="Linked examples">
      <h2 className="text-sm font-semibold text-foreground">Linked examples</h2>
      <p className="text-xs text-muted">The two charts are one link group: hovering either draws the cursor time in the other, and zooming or panning either
        (scroll, drag, range buttons) moves both.</p>
      <ChartSyncContext.Provider value={examples}>
        <div className="grid gap-4 xl:grid-cols-2">
          <ConfiguredChart config={EXAMPLES[0]} />
          <ConfiguredChart config={EXAMPLES[1]} />
        </div>
      </ChartSyncContext.Provider>
      <ConfiguredChart config={EXAMPLES[2]} />
    </section>

    <section className="space-y-3" aria-label="Chart builder">
      <h2 className="text-sm font-semibold text-foreground">Chart builder</h2>
      <div className="grid gap-4 xl:grid-cols-[minmax(320px,420px)_1fr]">
        <Builder draft={draft} onChange={setDraft} />
        <div className="space-y-3">
          <ChartSyncContext.Provider value={linked}>
            {valid.ok ? <ConfiguredChart key={`${valid.config.kind}:${valid.config.series.map(s => s.dataset).join(',')}`} config={valid.config} />
              : <div className="rounded-xl border border-dashed border-edge p-6 text-sm text-muted">
                {draft.series.length ? valid.errors.join(' · ') : 'Add a dataset to preview the chart.'}
              </div>}
          </ChartSyncContext.Provider>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <button
              type="button"
              disabled={!valid.ok}
              onClick={save}
              className="rounded-md border border-edge bg-hover px-3 py-1.5 text-foreground disabled:opacity-40"
            >Save</button>
            <button
              type="button"
              disabled={!valid.ok}
              onClick={copyLink}
              className="rounded-md border border-edge px-3 py-1.5 text-foreground disabled:opacity-40"
            >Copy link</button>
            <button type="button" onClick={() => setDraft(blank())} className="rounded-md border border-edge px-3 py-1.5 text-muted">New</button>
            {message ? <span role="status" className="text-muted">{message}</span> : null}
          </div>
          {shareUrl ? <input type="url" aria-label="Chart link" value={shareUrl} readOnly onFocus={event => event.currentTarget.select()}
            className="w-full rounded-md border border-edge bg-ink px-2 py-1.5 text-xs" /> : null}
          <SavedList
            charts={saved.charts}
            invalid={saved.invalid.length}
            onOpen={c => setDraft(c)}
            onRemove={id => setSaved(removeChart(
              browserStorage,
              id
            ))}
          />
        </div>
      </div>
    </section>
  </div>
}

function SavedList({ charts, invalid, onOpen, onRemove }: {
  charts: ChartConfig[];
  invalid: number;
  onOpen: (c: ChartConfig) => void;
  onRemove: (id: string) => void
}) {
  if (!charts.length && !invalid) return null
  return <div className="rounded-xl border border-edge bg-panel p-3 text-xs">
    <p className="mb-2 font-semibold text-foreground">Saved in this browser</p>
    <ul className="space-y-1">{charts.map(c => <li key={c.id} className="flex items-center justify-between gap-3">
      <button type="button" className="text-left text-accent-text hover:underline" onClick={() => onOpen(c)}>{c.title}</button>
      <span className="text-muted">{c.kind} · {c.series.length} series <button
        type="button"
        className="ml-2 text-negative hover:underline"
        onClick={() => onRemove(c.id)}
      >Remove</button></span>
    </li>)}</ul>
    {invalid ? <p className="mt-2 text-amber">{invalid} saved configurations no longer validate and are kept unchanged.</p> : null}
  </div>
}

const STYLES: SeriesStyle[] = ['line', 'area', 'bar']
const KINDS: Array<{ value: ChartKind; label: string }> = [
  { value: 'timeseries', label: 'Time series' }, { value: 'ohlcv', label: 'Candlesticks' }, { value: 'heatmap', label: 'Year × month heatmap' },
  { value: 'seasonality', label: 'Seasonality' }, { value: 'scatter', label: 'Scatter (X vs Y)' }, { value: 'histogram', label: 'Histogram' },
  { value: 'curve', label: 'Futures curve' }, { value: 'returns', label: 'Monthly return statistics' },
]

function Builder({ draft, onChange }: { draft: ChartConfig; onChange: (c: ChartConfig) => void }) {
  const set = (patch: Partial<ChartConfig>) => onChange({ ...draft, ...patch })
  const setSeries = (i: number, patch: Partial<SeriesConfig>) => set({ series: draft.series.map((s, j) => (j === i ? { ...s, ...patch } : s)) })
  const full = draft.kind === 'scatter' ? draft.series.length >= 2 : SINGLE_DATASET_KINDS.includes(draft.kind) && draft.series.length >= 1
  return <div className="space-y-3 rounded-xl border border-edge bg-panel p-3 text-xs">
    <label className="block space-y-1">
      <span className="text-muted">Title</span>
      <input
        value={draft.title}
        onChange={e => set({ title: e.target.value })}
        className="w-full rounded-md border border-edge bg-ink px-2 py-1.5 text-foreground"
      />
    </label>
    <div className="space-y-1">
      <span className="text-muted">Chart type</span>
      <Select
        label="Chart type"
        value={draft.kind}
        options={KINDS.map(k => k.value)}
        labels={Object.fromEntries(KINDS.map(k => [
          k.value,
          k.label
        ]))}
        onChange={v => {
        const kind = v as ChartKind
        // Datasets carry over where the new type can use them (a curve dataset only feeds curve charts).
        const usable = draft.series.filter(s => (kind === 'curve') === s.dataset.startsWith('curve:'))
        set({
          kind,
            series: kind === 'scatter' ? usable.slice(0, 2) : SINGLE_DATASET_KINDS.includes(kind) ? usable.slice(0, 1) : usable,
          ...(kind === 'ohlcv' ? { priceScale: 'linear' as const } : {}),
            ...(kind === 'heatmap' ? { matrix: {
                layout: 'year-month' as const,
                aggregate: 'mean' as const
              } } : {}),
        })
      }}
      />
    </div>
    <div className="space-y-2">
      <span className="text-muted">Series</span>
      {draft.series.map((s, i) => <div key={i} className="space-y-1.5 rounded-lg border border-edge p-2">
        <div className="flex items-center justify-between gap-2">
          <span
            className="truncate font-mono text-[10px] text-subtle"
            title={s.dataset}
          >
            {s.label || s.dataset}
          </span>
          <button type="button" className="text-negative" onClick={() => set({ series: draft.series.filter((_, j) => j !== i) })}>Remove</button>
        </div>
        {draft.kind === 'timeseries' ? <div className="grid grid-cols-2 gap-1.5">
          <Select label="Style" value={s.style ?? 'line'} options={STYLES} onChange={v => setSeries(i, { style: v as SeriesStyle })} />
          <Select label="Axis" value={s.axis ?? 'left'} options={['left', 'right']} onChange={v => setSeries(i, { axis: v as Axis })} />
          <Select
            label="Transform"
            value={s.transform ?? 'level'}
            options={TRANSFORMS.map(t => t.value)}
            labels={Object.fromEntries(TRANSFORMS.map(t => [
              t.value,
              t.label
            ]))}
            onChange={v => setSeries(
              i,
              { transform: v as Transform }
            )}
          />
          {s.style === 'bar' ? <label className="block">
            <span className="sr-only">Stack group</span>
            <input
              aria-label="Stack group"
              placeholder="Stack group (optional)"
              value={s.stack ?? ''}
            onChange={e => setSeries(
                i,
                { stack: e.target.value || undefined }
              )}
              className="w-full rounded-md border border-edge bg-ink px-1.5 py-1 text-foreground"
            />
          </label> : null}
          {s.dataset.startsWith('futures:') ? <Select
            label="Field"
            value={s.field ?? 'close'}
            options={[
              'close',
              'open',
              'high',
              'low',
              'volume'
            ]}
            onChange={v => setSeries(
              i,
              { field: v as SeriesConfig['field'] }
            )}
          /> : null}
        </div> : ['seasonality', 'scatter', 'histogram', 'heatmap'].includes(draft.kind) ? <div className="grid grid-cols-2 gap-1.5">
          <Select
            label="Transform"
            value={s.transform ?? 'level'}
            options={TRANSFORMS.filter(t => t.value !== 'rebase_100').map(t => t.value)}
            labels={Object.fromEntries(TRANSFORMS.map(t => [
              t.value,
              t.label
            ]))}
            onChange={v => setSeries(
              i,
              { transform: v as Transform }
            )}
          />
          {s.dataset.startsWith('futures:') ? <Select
            label="Field"
            value={s.field ?? 'close'}
            options={[
              'close',
              'open',
              'high',
              'low',
              'volume'
            ]}
            onChange={v => setSeries(
              i,
              { field: v as SeriesConfig['field'] }
            )}
          /> : null}
        </div> : null}
      </div>)}
      {draft.kind === 'scatter' && draft.series.length < 2 ? <p className="text-muted">
        {draft.series.length ? 'Now pick the Y series.' : 'Pick the X series first, then Y.'}
      </p> : null}
      {!full ? <DatasetPicker kind={draft.kind} onPick={d => set({ series: [...draft.series, { dataset: d.id, label: d.title }] })} /> : null}
    </div>
    {draft.kind === 'timeseries' ? <label className="flex items-center gap-2"><input
      type="checkbox"
      checked={draft.zeroLine === true}
      onChange={e => set({ zeroLine: e.target.checked || undefined })}
    /> <span className="text-muted">Zero line</span></label> : null}
    {draft.kind === 'timeseries' || draft.kind === 'ohlcv' ? <label className="flex items-center gap-2"><input
      type="checkbox"
      checked={draft.brush === true}
      onChange={e => set({ brush: e.target.checked || undefined })}
    /> <span className="text-muted">History navigator</span></label> : null}
    {draft.kind === 'seasonality' ? <div className="grid grid-cols-3 gap-1.5">
      <Select
        label="Align by"
        value={draft.seasonality?.alignment ?? 'month'}
        options={[
          'month',
          'week',
          'day'
        ]}
        labels={{
          month: 'By month',
          week: 'By ISO week',
          day: 'By day'
        }}
        onChange={v => set({ seasonality: { years: 5, aggregate: 'mean', ...draft.seasonality, alignment: v as 'month' | 'week' | 'day' } })}
      />
      <Select
        label="Range years"
        value={String(draft.seasonality?.years ?? 5)}
        options={[
          '3',
          '5',
          '10'
        ]}
        labels={{
          3: '3-year range',
          5: '5-year range',
          10: '10-year range'
        }}
        onChange={v => set({ seasonality: { alignment: 'month', aggregate: 'mean', ...draft.seasonality, years: Number(v) } })}
      />
      <Select
        label="Slot value"
        value={draft.seasonality?.aggregate ?? 'mean'}
        options={[
          'mean',
          'last'
        ]}
        labels={{
          mean: 'Slot average',
          last: 'Last in slot'
        }}
        onChange={v => set({ seasonality: { alignment: 'month', years: 5, ...draft.seasonality, aggregate: v as 'mean' | 'last' } })}
      />
    </div> : null}
    {draft.kind === 'scatter' ? <label className="flex items-center gap-2"><input
      type="checkbox"
      checked={draft.scatter?.fit !== false}
      onChange={e => set({ scatter: {
          recent: 1,
          ...draft.scatter,
          fit: e.target.checked
        } })}
    /> <span className="text-muted">Least-squares fit</span></label> : null}
    {draft.kind === 'histogram' ? <Select
      label="Bins"
      value={String(draft.histogram?.bins ?? 30)}
      options={[
        '10',
        '20',
        '30',
        '50'
      ]}
      labels={{
        10: '10 bins',
        20: '20 bins',
        30: '30 bins',
        50: '50 bins'
      }}
      onChange={v => set({ histogram: { bins: Number(v) } })}
    /> : null}
    {draft.kind === 'curve' ? <div className="grid grid-cols-2 items-end gap-1.5">
      <Select
        label="Measure"
        value={draft.curve?.measure ?? 'price'}
        options={[
          'price',
          'spread'
        ]}
        labels={{
          price: 'Price by contract',
          spread: 'Adjacent spreads'
        }}
        onChange={v => set({ curve: { ...draft.curve, measure: v === 'spread' ? 'spread' : undefined } })}
      />
      <label className="flex items-center gap-2"><input
        type="checkbox"
        checked={draft.curve?.changes === true}
        onChange={e => set({ curve: {
            ...draft.curve,
            changes: e.target.checked || undefined
          } })}
      /> <span className="text-muted">Change vs the second snapshot</span></label>
    </div> : null}
    {draft.kind === 'returns' ? <Select
      label="Window"
      value={String(draft.returns?.years ?? 10)}
      options={[
        '5',
        '10',
        '15',
        '20'
      ]}
      labels={{
        5: '5 completed years',
        10: '10 completed years',
        15: '15 completed years',
        20: '20 completed years'
      }}
      onChange={v => set({ returns: { ...draft.returns, years: Number(v) } })}
    /> : null}
    {draft.kind === 'heatmap' ? <Select
      label="Cell value"
      value={draft.matrix?.aggregate ?? 'mean'}
      options={[
        'mean',
        'last'
      ]}
      labels={{
        mean: 'Monthly average',
        last: 'Month-end (last observation)'
      }}
      onChange={v => set({ matrix: { layout: 'year-month', aggregate: v as 'mean' | 'last' } })}
    /> : null}
  </div>
}

function Select({ label, value, options, labels, onChange }: {
  label: string;
  value: string;
  options: string[];
  labels?: Record<string, string>;
  onChange: (v: string) => void
}) {
  return <label className="block">
    <span className="sr-only">{label}</span>
    <select
      aria-label={label}
      value={value}
      onChange={e => onChange(e.target.value)}
      className="w-full rounded-md border border-edge bg-ink px-1.5 py-1 text-foreground"
    >
      {options.map(o => <option key={o} value={o}>{labels?.[o] ?? `${label}: ${o}`}</option>)}
    </select>
  </label>
}

function DatasetPicker({ kind, onPick }: { kind: ChartKind; onPick: (d: DatasetDescriptor) => void }) {
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<DatasetDescriptor[]>([])
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let active = true
    const timer = setTimeout(() => {
      searchAll(query).then(found => {
        if (!active) return
        setResults(found)
        setError(null)
      }).catch((e: unknown) => {
        if (!active) return
        if ((e as { name?: string }).name !== 'AbortError') setError(e instanceof Error ? e.message : String(e))
      })
    }, 200)
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [query])
  const usable = results.filter(d => (kind === 'ohlcv' ? d.kind === 'ohlcv' : kind === 'curve' ? d.kind === 'curve' : d.kind !== 'curve'))
  return <div className="space-y-1">
    <input
      value={query}
      onChange={e => setQuery(e.target.value)}
      placeholder={kind === 'ohlcv' || kind === 'curve' ? 'Futures product (CL, BZ, HO…)' : 'Search datasets: “cushing stocks”, “brent”, “japan crude imports”…'}
      aria-label="Search datasets"
      className="w-full rounded-md border border-edge bg-ink px-2 py-1.5 text-foreground"
    />
    {error ? <p className="text-negative">{error}</p> : null}
    <ul className="max-h-56 overflow-y-auto rounded-md border border-edge">
      {usable.map(d => <li key={d.id}><button type="button" onClick={() => onPick(d)} className="w-full px-2 py-1 text-left hover:bg-hover">
        <span className="block text-foreground">{d.title}</span>
        <span className="block text-[10px] text-muted">{d.source} · {d.frequency} · {d.unit}{d.kind === 'ohlcv' ? ' · OHLCV' : d.kind === 'curve' ? ' · curve' : ''}</span>
      </button></li>)}
      {!usable.length ? <li className="px-2 py-1 text-muted">{query ? 'No matching datasets.' : 'Type to search; futures bars are listed first.'}</li> : null}
    </ul>
  </div>
}
