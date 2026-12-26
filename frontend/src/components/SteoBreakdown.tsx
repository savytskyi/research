import { useState } from 'react'
import type { SteoPageData } from '../types/steo'
import { DataFreshness } from './DataFreshness'
import { fixed, type Reading } from '../lib/numbers'

const groups = {
  liquids: { label: 'Liquids production', match: /^(papr_|t3b_papr_)/ },
  crude: { label: 'Crude oil production', match: /^copr/ },
  demand: { label: 'Liquids consumption', match: /^patc/ },
  inventories: { label: 'Reported inventories', match: /^(pasc_|cosxpus|cosqpus|pasxpus|mgtspus|dfpspus|jfpspus|rfpspus|ottspus)/ },
  spare: { label: 'Published surplus capacity', match: /^cops_/ }
}
const value = (x: Reading) => fixed(x, 3)

export function SteoBreakdown({ data }: { data: SteoPageData }) {
  const [group, setGroup] = useState<keyof typeof groups>('liquids')
  const [target, setTarget] = useState('')
  const months = [...new Set(Object.values(data.curves).flatMap(points => points.map(p => p.period)))].sort()
  const period = months.includes(target) ? target : months.includes(data.vintage) ? data.vintage : months.at(-1) || ''
  const rows = Object.entries(data.series).filter(([code]) => groups[group].match.test(code)).map(([code, meta]) => ({
    code,
    meta,
    point: data.curves[code]?.find(p => p.period === period)
  }))
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-3">
    <h2 className="font-semibold">Country and region breakdowns</h2>
    <DataFreshness sources={['steo']} />
    <div className="flex flex-wrap gap-3 text-sm">
      <label>Measure <select
        aria-label="STEO breakdown measure"
        className="bg-hover ml-2 p-2"
        value={group}
        onChange={e => setGroup(e.target.value as keyof typeof groups)}
      >
        {Object.entries(groups).map(([key, item]) => <option
          key={key}
          value={key}
        >
          {item.label}
        </option>)}
      </select></label>
      <label>Target month <select
        aria-label="STEO breakdown month"
        className="bg-hover ml-2 p-2"
        value={period}
        onChange={e => setTarget(e.target.value)}
      >
        {months.map(month => <option key={month}>
          {month}
        </option>)}
      </select></label>
    </div>
    <p className="text-xs text-muted">Published aggregates, regions and countries overlap. Do not sum this table. A dash means the source does not publish a
      value for this target; no country forecast is inferred.</p>
    <div className="max-h-80 overflow-auto">
      <table className="w-full text-xs text-left">
        <thead>
          <tr>
            <th>Country / region / aggregate</th>
            <th>Series</th>
            <th>Value</th>
            <th>Unit</th>
            <th>Status</th>
            <th>Previous release</th>
            <th>Revision</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(({ code, meta, point }) => <tr
            className="border-t border-edge"
            key={code}
          >
            <td className="py-2">
              {meta.label}
            </td>
            <td>
              {code}
            </td>
            <td>
              {value(point?.value)}
            </td>
            <td>
              {meta.unit}
            </td>
            <td>
              {!point ? 'Unavailable' : point.status === 'historical' ? 'Reported history' : 'Estimate / forecast'}
            </td>
            <td>
              {value(point?.previous)}
            </td>
            <td>
              {value(point?.revision)}
            </td>
          </tr>)}
        </tbody>
      </table>
    </div>
    {!rows.length && <p className="text-xs text-muted">No published series in this category for the selected release.</p>}
  </section>
}
