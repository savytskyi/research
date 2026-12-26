import { ScatterRowsChart } from '@savytskyi/charts/views/ScatterRowsChart'
import { Chip } from '../../components/Chip'
import { Panel } from '../../components/ResearchPanel'
import { Fragment, useState } from 'react'
import { agreementTone } from '../../lib/marketStructure'
import type { MarketStructureOverview, MatrixRow } from '../../../shared/types/marketStructure'

import { Fold, SERIES } from './presentation'
import { rowAction } from '../../lib/rowAction'

function Side({ title, reading, extra }: { title: string; reading: MatrixRow['fundamental'] | MatrixRow['market']; extra?: string }) {
  if (!reading) return <div className="text-muted">{title}: unavailable</div>
  return (
    <div>
      <div className="text-foreground">{reading.text}</div>
      <div className="text-[10px] text-muted">{extra}{reading.freshness !== 'current' ? ` · ${reading.freshness}` : ''}</div>
    </div>
  )
}

export function Matrix({ rows, summary }: { rows: MatrixRow[]; summary: MarketStructureOverview['matrix_summary'] }) {
  const [open, setOpen] = useState<string | null>(null)
  return (
    <Panel className="scroll-mt-4"
      sources={[
        'pricing',
        'eia_weekly',
        'steo',
        'jodi'
      ]}
      id="matrix"
      title="Confirmation matrix"
      aside={`${summary.counts.agree} agree · ${summary.counts.disagree} disagree · ${summary.counts.neutral} neutral · ${summary.counts.unavailable} unavailable`}
    >
      <div className="overflow-x-auto">
        <table className="w-full min-w-[980px] text-left text-xs">
          <thead className="text-[10px] uppercase tracking-wider text-muted"><tr className="border-b border-edge">
            <th className="px-3 py-2">Comparison</th><th className="px-2 py-2">Fundamental signal</th><th className="px-2 py-2">Market spread</th>
            <th className="px-2 py-2">Agreement</th><th className="px-2 py-2">Evidence</th><th className="px-2 py-2">History</th>
          </tr></thead>
          <tbody>
            {rows.map(r => {
              const f = r.fundamental, m = r.market
              return (
                <Fragment key={r.id}>
                  <tr className="cursor-pointer border-b border-edge/50 align-top hover:bg-white/[0.03]" {...rowAction(() => setOpen(open === r.id ? null : r.id), open === r.id)}>
                    <td className="px-3 py-2">
                      <div className="font-semibold text-white">
                        {r.title}
                      </div>
                      <div className="text-[10px] text-muted">{r.kind === 'change' ? 'changes' : 'levels'} · expected {r.expected_sign < 0 ? 'inverse' : 'same-direction'}</div>
                    </td>
                    <td className="max-w-[300px] px-2 py-2">
                      <Side
                        title="Fundamental"
                        reading={f}
                        extra={f ? `${f.period ?? ''}${f.observed_at ? ` · released ${new Date(f.observed_at).toISOString().slice(
                          0,
                          16
                        ).replace(
                          'T',
                          ' '
                        )} UTC` : ''}` : undefined}
                      />
                    </td>
                    <td className="max-w-[300px] px-2 py-2">
                      <Side
                        title="Market"
                        reading={m}
                        extra={m ? `${m.basis_label} · ${m.date}${m.observed_at ? ` ${new Date(m.observed_at).toISOString().slice(
                          11,
                          16
                        )} UTC` : ''}` : undefined}
                      />
                    </td>
                    <td className="px-2 py-2"><Chip label={r.agreement} tone={agreementTone(r.agreement)} /></td>
                    <td className="px-2 py-2">
                      <Chip
                        label={r.strength}
                        tone={r.strength === 'strong' || r.strength === 'moderate' ? 'neutral' : 'muted'}
                        title={r.reasons.join('\n')}
                      />
                      {r.score != null ? <span className="ml-1 text-[10px] text-muted">
                        {r.score}
                      </span> : null}
                    </td>
                    <td className="px-2 py-2 text-[11px]">
                      {r.history.available ? <span title={r.history.note}>ρ {r.history.rho!.toFixed(2)} · n {r.history.n} · {r.history.support}</span> : <span className="text-muted">
                        {r.history.reason}
                      </span>}
                    </td>
                  </tr>
                  {open === r.id ? (
                    <tr className="border-b border-edge/50 bg-ink/40"><td colSpan={6} className="px-3 py-3">
                      <div className="grid gap-4 lg:grid-cols-[1fr_1.2fr]">
                        <div className="space-y-1.5 text-[11px] leading-5 text-subtle">
                          <p>{r.rationale}</p>
                          <p className="text-muted">Score: {r.reasons.length ? r.reasons.join('; ') : '—'}.</p>
                          {r.history.available ? <p className="text-muted">{r.history.note} {r.history.basis} basis ({r.history.ref}), {r.history.start} – {r.history.end}.</p> : null}
                        </div>
                        {r.history.available && r.history.points?.length ? (
                          <div className="h-[220px]" role="img" aria-label="Matched weekly observations">
                            <ScatterRowsChart
                              title="Matched weekly observations"
                              height={220}
                              legend={false}
                              x={{
                                value: 'x',
                                label:
                                  r.kind === 'change' ? 'fundamental 4-week change' : 'fundamental (vs seasonal norm / level)',
                                format: value => value.toLocaleString('en-US', { maximumFractionDigits: 0 }),
                              }}
                              y={{ value: 'y', label: r.spread_label, format: value => value.toFixed(1) }}
                              series={[{ rows: r.history.points, label: r.spread_label, color: SERIES[0], opacity: 0.35 }]}
                            />
                          </div>
                        ) : null}
                      </div>
                    </td></tr>
                  ) : null}
                </Fragment>
              )
            })}
          </tbody>
        </table>
      </div>
      <p className="px-3 pt-2 text-[10px] text-muted">Hover a strength chip for its score breakdown; click a row for the rationale and historical scatter.</p>
      <Fold className="px-3 pb-2 pt-1" label="How agreement and evidence strength are scored">
        <p>Agreement = sign(fundamental vs norm) × sign(spread vs its history) × expected sign. Evidence strength: {summary.rule}</p>
      </Fold>
    </Panel>
  )
}
