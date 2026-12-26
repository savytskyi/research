import { useMemo } from 'react'
import { ConfiguredDatasetChart } from '@savytskyi/charts'
import { parseChartConfig } from '@savytskyi/charts/core/config'
import type { ToolChart, ToolStep } from './api.ts'

const ROWS = 60
const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)
const isScalar = (value: unknown) => value === null || ['string', 'number', 'boolean'].includes(typeof value)

function cell(value: unknown) {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'number') return Number.isInteger(value) ? String(value) : String(Number(value.toPrecision(8)))
  return isScalar(value) ? String(value) : JSON.stringify(value)
}

function Table({ columns, rows }: { columns: string[]; rows: unknown[][] }) {
  return <div className="max-h-96 overflow-auto">
    <table className="w-full text-table">
      <thead><tr>{columns.map(name => <th key={name} className="sticky top-0 bg-panel px-2 py-1 text-left font-medium text-muted">{name}</th>)}</tr></thead>
      <tbody>{rows.slice(0, ROWS).map((row, index) => <tr key={index} className="border-t border-edge">
        {row.map((value, at) => <td key={at} className={`max-w-xs break-words px-2 py-1 align-top ${typeof value === 'number' ? 'text-right font-mono tabular-nums' : ''}`}>{cell(value)}</td>)}
      </tr>)}</tbody>
    </table>
    {rows.length > ROWS && <p className="px-2 py-1 text-label text-muted">{rows.length - ROWS} more rows</p>}
  </div>
}

/** A tool result without knowledge of the tool: scalars, tables and nested parts. */
function Value({ value, depth = 0 }: { value: unknown; depth?: number }) {
  if (isScalar(value)) return <span className="break-words font-mono text-table">{cell(value)}</span>
  if (Array.isArray(value)) {
    if (!value.length) return <span className="text-muted">none</span>
    if (value.every(isRecord)) {
      const columns = [...new Set(value.slice(0, ROWS).flatMap(Object.keys))]
      if (columns.length <= 12) return <Table columns={columns} rows={value.map(row => columns.map(name => row[name]))} />
    }
    if (value.every(Array.isArray)) return <Table columns={(value[0] as unknown[]).map((_, index) => String(index + 1))} rows={value as unknown[][]} />
    if (value.every(isScalar)) return <span className="break-words font-mono text-table">{value.map(cell).join(', ')}</span>
  }
  if (isRecord(value) && depth < 4) {
    if (Array.isArray(value.columns) && value.columns.every(item => typeof item === 'string') && Array.isArray(value.rows)) {
      const { columns, rows, ...rest } = value
      return <><Value value={rest} depth={depth} /><Table columns={columns} rows={rows as unknown[][]} /></>
    }
    return <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[max-content_minmax(0,1fr)]">
      {Object.entries(value).map(([name, item]) => <div key={name} className="contents">
        <dt className="text-table text-muted">{name.replaceAll('_', ' ')}</dt><dd className="min-w-0"><Value value={item} depth={depth + 1} /></dd>
      </div>)}
    </dl>
  }
  return <pre className="max-h-72 overflow-auto whitespace-pre-wrap text-table">{JSON.stringify(value, null, 1)}</pre>
}

/** The tool names stored series and options. The chart library validates and draws them; no code comes from the model. */
export function ChartResult({ id, chart }: { id: string; chart: ToolChart }) {
  const parsed = useMemo(() => parseChartConfig({
    version: 1, id: `ai:${id}`, title: chart.title, kind: chart.kind, range: 'MAX',
    series: chart.series.map(({ dataset, label, axis }) => ({ dataset, label, axis })),
  }), [id, chart])
  const datasets = useMemo(() => Object.values(chart.datasets) as Parameters<typeof ConfiguredDatasetChart>[0]['datasets'], [chart])
  if (!parsed.ok) return <p className="text-body text-negative">The chart could not be drawn: {parsed.errors[0]}</p>
  return <ConfiguredDatasetChart config={parsed.config} datasets={datasets} height={340} />
}

const label = (name: string) => name.replace(/^plugin_/, '').replaceAll('_', ' ')

function summary(values: Record<string, unknown>) {
  const text = Object.entries(values).filter(([, value]) => value !== null && value !== '').map(([name, value]) => `${name}: ${cell(value)}`).join(' · ')
  return text.length > 140 ? `${text.slice(0, 140)}…` : text
}

function state(step: ToolStep, running: boolean) {
  if (step.ok === undefined) return running ? ['Running…', 'text-accent-text'] : ['Stopped', 'text-muted']
  if (!step.ok) return ['No result', 'text-amber']
  return [`${((step.elapsed_ms ?? 0) / 1000).toFixed(1)} s`, 'text-muted']
}

export function ToolSteps({ steps, running }: { steps: ToolStep[]; running: boolean }) {
  return <div className="space-y-2">
    <ul className="divide-y divide-edge rounded-panel border border-edge">
      {steps.map(step => {
        const [text, tone] = state(step, running)
        return <li key={step.id}>
          <details>
            <summary className="flex cursor-pointer flex-wrap items-baseline gap-x-2 px-3 py-1.5 text-body">
              <span className="font-medium">{label(step.name)}</span>
              <span className="min-w-0 flex-1 truncate text-table text-muted">{summary(step.arguments)}</span>
              {!!step.withheld?.length && <span className="text-label text-amber" title={step.withheld.join(', ')}>Not shared with the model</span>}
              <span className={`text-label ${tone}`} role={step.ok === undefined ? 'status' : undefined}>{text}</span>
            </summary>
            <div className="space-y-2 border-t border-edge px-3 py-2">
              {!!step.withheld?.length && <p className="text-table text-muted">Shown on this screen only. The terms of {step.withheld.join(', ')} were not verified for external AI services.</p>}
              {step.local === undefined ? <p className="text-table text-muted">No result yet.</p> : <Value value={step.local} />}
            </div>
          </details>
        </li>
      })}
    </ul>
    {steps.map(step => step.chart && <ChartResult key={step.id} id={step.id} chart={step.chart} />)}
  </div>
}
