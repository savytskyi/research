import { CompactSegmented } from '../../components/Controls'
import { Panel } from '../../components/ResearchPanel'
import { useState } from 'react'
import { ChartRowTooltip, RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { DECREASE, formatKbd, formatMbd, formatShare, INCREASE, TOTAL, waterfallBars } from '../../lib/supplyDemand'
import type {
  Balance, SupplyDemandOverview,
  Waterfall
} from '../../../shared/types/supplyDemand'

import { signed } from './presentation'

// Balance ----------------------------------------------------------------------------------------------------------------
export function BalancePanel({ b }: { b: SupplyDemandOverview['balance'] }) {
  const [table, setTable] = useState(false)
  if (!b.available) return <Panel className="scroll-mt-4" sources={['steo']} title="Implied balance" id="balance"><p className="p-4 text-xs text-muted">{b.reason}</p></Panel>
  const data = b as Balance
  const rows = data.rows.map(r => ({ ...r, err: r.uncertainty ?? 0 }))
  return (
    <Panel className="scroll-mt-4"
      sources={['steo']}
      title="Implied balance: supply minus demand"
      id="balance"
      aside={<CompactSegmented variant="roomy-flush"
        label="View"
        value={table ? 'table' : 'chart'}
        options={[
          [
            'chart',
            'Chart'
          ],
          [
            'table',
            'Table'
          ]
        ]}
        onChange={v => setTable(v === 'table')}
      />}
    >
      <div className="space-y-3 p-4">
        {table ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[820px] text-left text-[11px]">
              <thead className="text-muted">
                <tr>
                  {[
                    'Month',
                    'Basis',
                    'Supply',
                    'Demand',
                    'Balance',
                    '± typical revision',
                    'Rev. vs prior release',
                    'Reported OECD Δ',
                    'Residual',
                    'OECD commercial Δ'
                  ].map(h => <th
                    key={h}
                    className="px-2 py-1 font-semibold"
                  >
                    {h}
                  </th>)}
                </tr>
              </thead>
              <tbody>{[...data.rows].reverse().map(r => (
                <tr key={r.period} className={`border-t border-edge/50 ${r.status === 'forecast' ? 'text-muted' : 'text-subtle'}`}>
                  <td className="px-2 py-1">
                    {r.period}
                  </td>
                  <td className="px-2 py-1">
                    {r.status === 'forecast' ? 'Includes EIA forecast' : `reported (lag ${r.lag_months})`}
                  </td>
                  <td className="px-2 py-1">{formatMbd(r.supply)}</td>
                  <td className="px-2 py-1">{formatMbd(r.demand)}</td>
                  <td className="px-2 py-1 font-semibold text-white">
                    {signed(r.balance)}
                  </td>
                  <td className="px-2 py-1">
                    {r.uncertainty != null ? `±${formatKbd(r.uncertainty)}` : '—'}
                  </td>
                  <td className="px-2 py-1" title={r.revision_vs_previous != null && !r.previous_reported ? 'The prior release lacks paired historical status' : undefined}>
                    {signed(r.revision_vs_previous)}
                  </td>
                  <td className="px-2 py-1">{signed(r.reported_oecd_build)}</td>
                  <td className="px-2 py-1">{signed(r.residual_build)}</td>
                  <td className="px-2 py-1">{signed(r.oecd_stock_change)}</td>
                </tr>))}</tbody>
            </table>
          </div>
        ) : (
          <div className="h-72">
            <RowsChart
              axisLabels={{ left: 'kb/d' }}
              rows={rows}
              height="100%"
              legend={false}
              x={{ kind: 'category', value: 'period' }}
              formatAxis={{ left: value => formatKbd(value, true, false) }}
              references={[{ value: 0, label: '', color: 'rgb(var(--color-muted))' }]}
              series={[
                {
                  id: 'balance',
                  value: 'balance',
                  label: 'Supply − demand (build + / draw −)',
                  kind: 'bar',
                  maxBarWidth: 18,
                  barRadius: 4,
                  bars: row => ({
                    fill: row.balance >= 0 ? INCREASE : DECREASE,
                    opacity: row.status === 'forecast' ? 0.35 : 1,
                    error:
                      row.err == null
                        ? undefined
                        : { below: row.err, above: row.err, color: 'rgb(var(--color-foreground))', opacity: 0.7 },
                  }),
                },
                {
                  id: 'reported_oecd_build',
                  value: 'reported_oecd_build',
                  label: 'Reported OECD stock change',
                  color: 'rgb(var(--color-foreground))',
                  dots: true,
                },
              ]}
              tooltip={(row, label, entries) => (
                <ChartRowTooltip
                  row={row}
                  label={label}
                  entries={entries}
                  format={(value, name) => [typeof value === 'number' ? signed(value) : String(value), name]}
                />
              )}
            />
          </div>
        )}
        <p className="flex flex-wrap gap-x-3 text-[11px] text-subtle">
          <span><span className="mr-1 inline-block h-2 w-2 rounded-sm" style={{ background: INCREASE }} />Implied build (supply &gt; demand)</span>
          <span><span className="mr-1 inline-block h-2 w-2 rounded-sm" style={{ background: DECREASE }} />Implied draw</span>
          <span><span className="mr-1 inline-block h-2 w-2 rounded-sm opacity-35" style={{ background: DECREASE }} />EIA forecast</span>
          <span><span className="mr-1 inline-block h-0.5 w-3 align-middle" style={{ background: '#e2e8f0' }} />Reported OECD stock change</span>
          <span className="text-muted">┬ typical revision</span>
        </p>
        <p className="text-[10px] leading-4 text-muted">Forecast months are excluded from the reading. Whiskers show the median absolute revision of the balance at each
          publication lag in archived releases; the 90th percentile is in the table and the revision breakdown. {data.rule}</p>
        <RevisionTable b={data} />
        <ul className="space-y-1 text-[11px] leading-4 text-muted">{data.coverage.map((c, i) => <li key={i}>• {c}</li>)}</ul>
      </div>
    </Panel>
  )
}

function RevisionTable({ b }: { b: Balance }) {
  return (
    <details className="text-[11px]">
      <summary className="cursor-pointer font-semibold text-subtle">Revision uncertainty by publication lag</summary>
      <table className="mt-2 text-left">
        <thead className="text-muted">
          <tr>
            {[
              'Lag (months)',
              'Releases',
              'Median |revision|',
              '90th pct |revision|'
            ].map(h => <th
              key={h}
              className="px-2 py-1 font-semibold"
            >
              {h}
            </th>)}
          </tr>
        </thead>
        <tbody>{b.revisions.map(r => (
          <tr
            key={r.lag}
            className="border-t border-edge/50 text-subtle"
          >
            <td className="px-2 py-1">
              {r.lag}
            </td>
            <td className="px-2 py-1">
              {r.n}
            </td>
            <td className="px-2 py-1">
              {formatKbd(r.median_abs)}
            </td>
            <td className="px-2 py-1">
              {formatKbd(r.p90_abs)}
            </td>
          </tr>
        ))}</tbody>
      </table>
      <p className="mt-1 text-muted">Each month's supply minus demand as first reported at that lag, compared with the newest release reporting it.
        Releases younger than a year are excluded, because their months are still being revised.</p>
    </details>
  )
}

// Waterfall ---------------------------------------------------------------------------------------------------------------
export function WaterfallPanel({ waterfalls }: { waterfalls: SupplyDemandOverview['waterfalls'] }) {
  const [kind, setKind] = useState<'supply' | 'demand'>('supply')
  const [basis, setBasis] = useState<'mom' | 'yoy'>('mom')
  const wf = waterfalls[`${kind}_${basis}`]
  return (
    <Panel className="scroll-mt-4" sources={['steo']} title="Change attribution (waterfall)" aside={<div className="flex gap-2">
      <CompactSegmented variant="roomy-flush" label="Side" value={kind} options={[['supply', 'Supply'], ['demand', 'Demand']]} onChange={setKind} />
      <CompactSegmented variant="roomy-flush" label="Basis" value={basis} options={[['mom', 'm/m'], ['yoy', 'y/y']]} onChange={setBasis} />
    </div>}>
      {wf.available ? <WaterfallChart wf={wf as Waterfall} /> : <p className="p-4 text-xs text-muted">{wf.reason}</p>}
    </Panel>
  )
}

function WaterfallChart({ wf }: { wf: Waterfall }) {
  const { bars, domain } = waterfallBars(wf.steps)
  const color = (type: string) => type === 'total' ? TOTAL : type === 'increase' ? INCREASE : DECREASE
  return (
    <div className="space-y-2 p-4">
      <div className="flex flex-wrap gap-x-4 text-[11px] text-subtle">
        <span>{wf.kind === 'supply' ? 'World supply' : 'World demand'} {formatMbd(wf.start_value)} → {formatMbd(wf.end_value)}</span>
        <span className="font-semibold text-white">{signed(wf.change)}</span>
        <span className="text-muted">gross +{formatKbd(wf.gross_increases)} / {formatKbd(wf.gross_decreases, true)}</span>
      </div>
      <div className="h-80">
        <RowsChart
          rows={bars}
          height={'100%'}
          x={{ kind: 'category', value: 'label' }}
          formatAxis={{ left: v => (v / 1000).toFixed(1) }}
          domain={{ left: domain }}
          legend={false}
          series={[
            {
              id: 'range',
              value: 'range',
              label: 'range',
              kind: 'bar' as const,
              maxBarWidth: 28,
              barRadius: [4, 4, 4, 4],
              bars: b => ({ fill: color(b.type) }),
            },
          ]}
          tooltip={(point, _label, entries) => {
            const active = true
            const payload = rowTooltipEntries(point, entries)
            const bar = active ? (payload?.[0]?.payload as (typeof bars)[number] | undefined) : undefined
            if (!bar) return null
            return (
              <div className="max-w-xs rounded border border-edge bg-panel p-2 text-[11px] text-foreground">
                <p className="font-semibold text-white">{bar.label}</p>
                <p>
                  {bar.type === 'total'
                    ? formatMbd(bar.value)
                    : `${signed(bar.value)}${bar.share != null ? ` · ${formatShare(bar.share)} of net change` : ''}`}
                </p>
                {bar.kind === 'other' ? <p className="text-muted">Remainder inside its published regional total</p> : null}
                {bar.members ? <p className="text-muted">{bar.members.join(', ')}</p> : null}
              </div>
            )
          }}
        />
      </div>
      <p className="text-[10px] leading-4 text-muted">
        <span className="mr-2"><span className="mr-1 inline-block h-2 w-2 rounded-sm" style={{ background: INCREASE }} />increase</span>
        <span className="mr-2"><span className="mr-1 inline-block h-2 w-2 rounded-sm" style={{ background: DECREASE }} />decrease</span>
        mb/d; the axis does not start at zero. {wf.source}, {wf.start} → {wf.end}. {wf.note} {wf.kind === 'supply' ? 'Supply increases loosen the balance.' : 'Demand increases tighten the balance.'}
      </p>
      {wf.warnings.length ? <ul className="text-[11px] text-amber/90">{wf.warnings.map((w, i) => <li key={i}>⚠ {w}</li>)}</ul> : null}
    </div>
  )
}
