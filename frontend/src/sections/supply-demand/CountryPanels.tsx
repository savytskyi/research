import { CompactSegmented } from '../../components/Controls'
import { Chip } from '../../components/Chip'
import { Panel } from '../../components/ResearchPanel'
import { useState } from 'react'
import { RowsChart, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { api } from '../../lib/api'
import { useApi } from '../../hooks/useApi'
import { COUNTRY_CHARTS, formatKbd, formatMbd, formatShare, groupLabel, mergeSeries, movers, SOURCE_COLORS } from '../../lib/supplyDemand'
import { ErrorState, LoadingState } from '../../components/LoadingState'
import type { EiaContributions, SteoCountry, SupplyDemandOverview } from '../../../shared/types/supplyDemand'

import { pct, signed } from './presentation'

// Country contributions ---------------------------------------------------------------------------------------------------
type ContribBasis = 'steo' | 'total_liquids' | 'crude_and_condensate'
type ContribRow = { iso2: string; country: string; group: string; period: string; value: number; mom: number | null; yoy: number | null
  mom_share: number | null; yoy_share: number | null; percentile: number | null; sample: number; source: string }

function contribRows(data: SupplyDemandOverview, basis: ContribBasis): { rows: ContribRow[]; meta: string } {
  if (basis === 'steo') {
    const c = data.contributions.steo
    return { rows: c.rows.map((r: SteoCountry) => ({ ...r, group: groupLabel(r.opec, r.opecplus) })),
      meta: `${c.label} · ${c.period} · ${c.note} Significance uses this release's history since ${c.rows[0]?.sample_start ?? '—'}.` }
  }
  const e: EiaContributions = data.contributions.eia_international[basis]
  if (!e.available) return { rows: [], meta: `${e.label}: ${e.reason}` }
  return {
    rows: e.rows.map(r => ({ ...r, group: r.region ?? '—' })),
    meta: `EIA International · ${e.label} · ${e.period} · world ${formatMbd(e.world)} (${signed(e.world_mom)} m/m). Sum of countries differs from EIA's world total by ${signed(e.unallocated)}. ${e.note}`
  }
}

export function ContributionsPanel({ data, onCountry }: { data: SupplyDemandOverview; onCountry: (iso2: string) => void }) {
  const [basis, setBasis] = useState<ContribBasis>('steo')
  const [change, setChange] = useState<'mom' | 'yoy'>('mom')
  const [full, setFull] = useState(false)
  const { rows, meta } = contribRows(data, basis)
  const { increases, decreases } = movers(rows, change)
  const list = (title: string, items: ContribRow[]) => (
    <div className="min-w-0">
      <h3 className="mb-1 text-[11px] font-bold uppercase tracking-wider text-subtle">{title}</h3>
      <table className="w-full text-left text-[11px]">
        <thead className="text-muted">
          <tr>
            {[
              'Country',
              'Group',
              'Δ',
              'Share of world Δ',
              'Significance',
              'Latest'
            ].map(h => <th
              key={h}
              className="px-1.5 py-1 font-semibold"
            >
              {h}
            </th>)}
          </tr>
        </thead>
        <tbody>{items.map(r => (
          <tr key={r.iso2} className="border-t border-edge/50 text-subtle">
            <td className="px-1.5 py-1">
              <button
                type="button"
                onClick={() => onCountry(r.iso2)}
                className="font-semibold text-foreground hover:underline"
              >
                {r.country}
              </button>
            </td>
            <td className="px-1.5 py-1 text-muted">{r.group}</td>
            <td className="px-1.5 py-1 font-semibold text-white">{signed(r[change])}</td>
            <td className="px-1.5 py-1">{formatShare(r[`${change}_share`])}</td>
            <td className="px-1.5 py-1" title={`Against ${r.sample} earlier monthly moves of this country`}>{change === 'mom' ? pct(r.percentile) : '—'}</td>
            <td className="px-1.5 py-1 text-muted">{formatKbd(r.value)}</td>
          </tr>))}</tbody>
      </table>
    </div>
  )
  return (
    <Panel className="scroll-mt-4" sources={['eia_international', 'steo']} title="Country contributions" id="countries" aside={<div className="flex flex-wrap gap-2">
      <CompactSegmented variant="roomy-flush"
        label="Basis"
        value={basis}
        options={[
          [
            'steo',
            'STEO liquids'
          ],
          [
            'total_liquids',
            'EIA Intl liquids'
          ],
          [
            'crude_and_condensate',
            'EIA Intl crude'
          ]
        ]}
        onChange={setBasis}
      />
      <CompactSegmented variant="roomy-flush" label="Change" value={change} options={[['mom', 'm/m'], ['yoy', 'y/y']]} onChange={setChange} />
    </div>}>
      <div className="space-y-3 p-4">
        <p className="text-[11px] leading-4 text-muted">{meta}</p>
        {rows.length ? <div className="grid gap-4 lg:grid-cols-2">{list('Largest increases', increases)}{list('Largest decreases', decreases)}</div> : null}
        {rows.length ? <button
          type="button"
          className="text-[11px] font-semibold text-accent-text hover:underline"
          onClick={() => setFull(!full)}
        >
          {full ? 'Hide full table' : `Full table (${rows.length} countries)`}
        </button> : null}
        {full ? <div className="max-h-96 overflow-auto">
          {list(
            'All countries by |Δ m/m|',
            [...rows].sort((a, b) => Math.abs(b.mom ?? 0) - Math.abs(a.mom ?? 0))
          )}
        </div> : null}
        <p className="text-[10px] text-muted">Observation month and source: {rows[0] ? `${rows[0].period} · ${rows[0].source}` : '—'}. Significance is the size of the m/m move against the country&apos;s own earlier moves.</p>
      </div>
    </Panel>
  )
}

export function CountryPanel({ iso2, asOf, onClose }: { iso2: string; asOf: string | null; onClose: () => void }) {
  const result = useApi(signal => api.supplyDemandCountry(iso2, asOf, signal), [iso2, asOf])
  const c = result.data
  return (
    <Panel className="scroll-mt-4"
      sources={[
        'eia_international',
        'steo',
        'opec',
        'jodi'
      ]}
      title={`Country drill-down · ${c?.name ?? iso2}`}
      id="country"
      aside={<button
        type="button"
        onClick={onClose}
        className="font-semibold text-accent-text hover:underline"
      >Close</button>}
    >
      {result.loading && !c ? <LoadingState label="Loading country sources…" /> : result.error || !c ? <div className="p-4">
        <ErrorState message={result.error || 'No data'} />
      </div> : (
        <div className="space-y-4 p-4">
          <div className="flex flex-wrap gap-2 text-[11px] text-muted">
            <Chip label={groupLabel(c.opec, c.opecplus)} />
            {c.contribution ? <span>STEO {c.release}: {formatKbd(c.contribution.value)} in {c.contribution.period}, {signed(c.contribution.mom)} m/m ({formatShare(c.contribution.mom_share)} of world), {signed(c.contribution.yoy)} y/y, {pct(c.contribution.percentile)}</span> : null}
          </div>
          <div className="grid gap-4 xl:grid-cols-3">
            {COUNTRY_CHARTS.map(chart => {
              const series = c.series.filter(s => chart.series.includes(s.id))
              if (!series.length) return null
              const rows = mergeSeries(series)
              return (
                <div key={chart.id} className="min-w-0">
                  <h3 className="text-[11px] font-bold uppercase tracking-wider text-subtle">{chart.title}</h3>
                  <div className="h-56">
                    <RowsChart
                      rows={rows}
                      height={'100%'}
                      x={{ kind: 'category', value: 'period' }}
                      formatAxis={{ left: v => formatKbd(v, false, false) }}
                      domain={{ left: ['auto', 'auto'] }}
                      legend={true}
                      series={[
                        ...series.map(s => ({
                          id: String(s.id),
                          value: s.id,
                          label: s.label,
                          color: SOURCE_COLORS[s.id],
                          width: 2,
                          dots: s.points.length < 6 ? { radius: 4 } : undefined,
                        })),
                      ]}
                      tooltip={(row, label, entries) => (
                        <ChartRowTooltip
                          row={row}
                          label={label}
                          entries={entries}
                          format={(v, name) => [typeof v === 'number' ? formatKbd(v) : String(v), String(name)]}
                        />
                      )}
                    />
                  </div>
                </div>
              )
            })}
          </div>
          <p className="text-[10px] leading-4 text-muted">{c.note} STEO lines include EIA forecast months after {c.release}. kb/d.</p>
          <ul className="grid gap-1 text-[11px] text-muted md:grid-cols-2">
            {c.definitions.map(d => <li key={d.id}><span className="font-semibold text-subtle">{d.label}:</span> {d.definition}</li>)}
          </ul>
        </div>
      )}
    </Panel>
  )
}
