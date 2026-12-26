import { useState } from 'react'
import { RowsChart, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { SegmentedControl } from '../../Controls'
import { ErrorState, LoadingState } from '../../LoadingState'
import { CALL_COLOR, fmtCount, fmtPrice, fmtShare, fmtUsd, NEUTRAL_COLOR, PUT_COLOR } from '../../../lib/optionsFlow'
import { CONVENTION_HINT, fmtDeltaOi, fmtGex, optionExpiryLabel } from '../../../lib/optionsGamma'
import type { GammaShare } from '../../../../shared/types/optionsGamma'
import { Panel, UpdatingTag } from '../OptionsShared'
import { useGamma } from './GammaContext'
import { CoverageLine, NoGamma, PanelNote, QualityWarnings, SignedHint, TipRow, tooltipBox, useGammaQuery } from './GammaShared'

type Measure = 'gross_gamma_exposure' | 'signed_gex_proxy' | 'call_gross_gamma_exposure' | 'put_gross_gamma_exposure' | 'delta_oi'
const MEASURES: Array<{ value: Measure; label: string; color: string }> = [
  { value: 'gross_gamma_exposure', label: 'Gross', color: NEUTRAL_COLOR },
  { value: 'signed_gex_proxy', label: 'Signed proxy', color: NEUTRAL_COLOR },
  { value: 'call_gross_gamma_exposure', label: 'Calls', color: CALL_COLOR },
  { value: 'put_gross_gamma_exposure', label: 'Puts', color: PUT_COLOR },
  { value: 'delta_oi', label: 'Delta', color: NEUTRAL_COLOR }
]
const SIGNED: Measure[] = ['signed_gex_proxy', 'delta_oi']
const fmtMeasure = (measure: Measure, value: number | null | undefined) => measure === 'delta_oi' ? fmtDeltaOi(
  value ?? null,
  true
) : fmtGex(
  value,
  measure === 'signed_gex_proxy'
)
const barColor = (measure: Measure, value: number | null) => SIGNED.includes(measure) ? ((value ?? 0) >= 0 ? '#37d39a' : '#ff6b6b') : MEASURES.find(item => item.value === measure)!.color
const axisFormat = (measure: Measure) => (value: number) => measure === 'delta_oi' ? fmtDeltaOi(value).replace(/ .*/, '') : fmtUsd(value)

type BarRow = { label: string; value: number | null; status: string; [key: string]: unknown }
function ChartTooltip({ active, payload, render }: { active?: boolean; payload?: Array<{ payload: BarRow }>; render: (row: BarRow) => React.ReactNode }) {
  const row = active && payload?.[0]?.payload
  return row ? <div className={tooltipBox}>{render(row)}</div> : null
}

/** 4. Gamma across the curve: Front · CLX26, 2nd · CLZ26, ... at one snapshot. */
function TermStructure() {
  const g = useGamma()
  const [measure, setMeasure] = useState<Measure>('gross_gamma_exposure')
  const term = useGammaQuery('gamma-term', { as_of: g.asOf })
  const data = term.data
  const rows: BarRow[] = (data?.rows ?? []).map(row => ({
    ...row, label: g.label(row.contract_rank, row.contract), value: row.status === 'ok' ? row[measure] : null
  }))
  const signed = measure === 'signed_gex_proxy'
  return <Panel
    title={<span className="inline-flex items-center">4 · Contract Term Structure{signed ? <SignedHint text={CONVENTION_HINT} /> : null}</span>}
    subtitle={`Gamma by futures contract at one snapshot, all option expiries of each contract. ${measure === 'delta_oi' ? 'Futures contracts of delta (Δ × OI).' : 'USD of delta notional per 1% move.'}`}
    actions={<>
      <UpdatingTag loading={term.loading && data != null} />
      <SegmentedControl
        label="Term structure measure"
        value={measure}
        onChange={setMeasure}
        options={MEASURES}
      />
    </>}
  >
    {term.error ? <ErrorState message={term.error} /> : !data ? <LoadingState label="Loading term structure…" /> : data.status !== 'ok' ? <NoGamma reason={data.reason} /> : <>
      <div style={{ height: 280 }} className="w-full" role="img" aria-label="Gamma by futures contract">
        <RowsChart
          rows={rows}
          height={'100%'}
          x={{ kind: 'category', value: 'label' }}
          formatAxis={{ left: axisFormat(measure) }}
          legend={false}
          references={[{ value: 0, color: '#64748b', label: '' }]}
          series={[
            {
              id: 'value',
              value: 'value',
              label: 'value',
              kind: 'bar' as const,
              maxBarWidth: 56,
              barRadius: [3, 3, 0, 0],
              bars: row => ({
                ...{ fill: barColor(measure, row.value), opacity: 0.85 },
                label: ((value: unknown) =>
                  measure === 'gross_gamma_exposure' && typeof value === 'number' ? fmtShare(value) : '')(
                  row['share_of_total_gross']
                ),
              }),
            },
          ]}
          tooltip={(row, _label, entries) => (
            <ChartTooltip
              render={row => (
                <>
                  <p className="mb-1 font-medium text-foreground">{row.label}</p>
                  {row.status !== 'ok' ? (
                    <p className="text-amber">{String(row.reason ?? 'No options data')}</p>
                  ) : (
                    <>
                      <TipRow
                        label={MEASURES.find(item => item.value === measure)?.label}
                        value={fmtMeasure(measure, row.value)}
                      />
                      <TipRow label="Share of curve gross" value={fmtShare(row.share_of_total_gross as number | null)} />
                      <TipRow label="Futures price" value={fmtPrice(row.future_price as number | null)} />
                      <TipRow label="Gamma flip proxy" value={fmtPrice(row.gamma_flip_proxy as number | null)} />
                      <TipRow label="Option OI" value={fmtCount(row.open_interest as number | null)} />
                    </>
                  )}
                </>
              )}
              active
              payload={rowTooltipEntries(row, entries)}
            />
          )}
        />
      </div>
      {rows.some(row => row.status !== 'ok') ? <PanelNote>No options data in this snapshot for {rows.filter(row => row.status !== 'ok').map(row => row.label).join(', ')} (shown empty, not zero).</PanelNote> : null}
      {data.omitted_contracts?.length ? <PanelNote>Beyond the {data.depth}th contract: {data.omitted_contracts.map(g.code).join(', ')}.</PanelNote> : null}
      <CoverageLine coverage={data.total?.coverage} label="Curve:" />
      <QualityWarnings quality={data.quality} />
    </>}
  </Panel>
}

type ContributionMeasure = Exclude<Measure, 'delta_oi'>
function ShareTable({ rows, measure, others }: {
  rows: Array<{
    id: string;
    label: string;
    share: GammaShare | undefined
  }>;
  measure: ContributionMeasure;
  others: (GammaShare & { count: number }) | null | undefined
}) {
  return <div className="overflow-x-auto">
    <table className="w-full min-w-[420px] text-xs">
      <thead>
        <tr className="text-left text-muted">
          <th className="py-1 font-medium">Component</th>
          <th className="text-right font-medium">Amount</th>
          <th className="text-right font-medium">% of total</th>
          <th
            className="text-right font-medium"
            title="|value| / sum of |values|"
          >% of |total|</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(row => <tr key={row.id} className="border-t border-edge">
          <td className="py-1 font-mono">{row.label}</td>
          <td className="text-right font-mono">{fmtMeasure(measure, row.share?.value)}</td>
          <td className="text-right font-mono">{fmtShare(row.share?.share_of_total)}</td>
          <td className="text-right font-mono text-muted">{fmtShare(row.share?.share_of_absolute)}</td>
        </tr>)}
        {others ? <tr className="border-t border-edge text-muted">
          <td className="py-1">Others ({others.count})</td>
          <td className="text-right font-mono">{fmtMeasure(measure, others.value)}</td>
          <td className="text-right font-mono">
            {fmtShare(others.share_of_total)}
          </td>
          <td className="text-right font-mono">
            {fmtShare(others.share_of_absolute)}
          </td>
        </tr> : null}
      </tbody>
    </table>
  </div>
}

function ShareBars({ rows, measure }: { rows: Array<{ id: string; label: string; share: GammaShare | undefined }>; measure: ContributionMeasure }) {
  const data = rows.map(row => ({ label: row.label, value: row.share?.value ?? null, share: row.share?.share_of_total ?? null, status: 'ok' }))
  return <div style={{ height: Math.max(140, data.length * 34 + 30) }} className="w-full" role="img" aria-label="Contribution by component">
    <RowsChart
      rows={data}
      height="100%"
      legend={false}
      horizontalBars
      x={{ kind: 'category', value: 'label' }}
      formatAxis={{ left: axisFormat(measure) }}
      references={[{ value: 0, label: '', color: '#64748b' }]}
      series={[
        {
          id: 'value',
          value: 'value',
          label: 'Amount',
          kind: 'bar',
          maxBarWidth: 22,
          barRadius: [0, 3, 3, 0],
          bars: row => ({
            fill: barColor(measure, row.value),
            opacity: 0.85,
            label: row.share == null ? undefined : fmtShare(row.share),
          }),
        },
      ]}
      tooltip={row => (
        <div className="rounded border border-edge bg-panel p-2 text-xs">
          <p className="mb-1 font-medium text-foreground">{row.label}</p>
          <TipRow label="Amount" value={fmtMeasure(measure, row.value)} />
          <TipRow label="Share of total" value={fmtShare(row.share)} />
        </div>
      )}
    />
  </div>
}

const CONTRIBUTION_MEASURES = MEASURES.filter((item): item is typeof item & { value: ContributionMeasure } => item.value !== 'delta_oi')

/** 5. Total CL gamma decomposed by actual futures contract. */
function ContractContribution() {
  const g = useGamma()
  const [measure, setMeasure] = useState<ContributionMeasure>('gross_gamma_exposure')
  const query = useGammaQuery('gamma-contributions', { as_of: g.asOf })
  const data = query.data
  const rows = (data?.contracts ?? []).map(row => ({ id: row.contract, label: `${g.code(row.contract)} · ${row.rank_label}`, share: row.measures[measure] }))
  return <Panel
    title={<span className="inline-flex items-center">5 · Contract Contribution{measure === 'signed_gex_proxy' ? <SignedHint text={CONVENTION_HINT} /> : null}</span>}
    subtitle={`Total CL ${CONTRIBUTION_MEASURES.find(item => item.value === measure)?.label.toLowerCase()} gamma by actual futures contract: amount and share of the total (${fmtGex(
      data?.totals?.[measure],
      measure === 'signed_gex_proxy'
    )}).`}
    actions={<>
      <UpdatingTag loading={query.loading && data != null} />
      <SegmentedControl
        label="Contribution measure"
        value={measure}
        onChange={setMeasure}
        options={CONTRIBUTION_MEASURES}
      />
    </>}
  >
    {query.error ? <ErrorState message={query.error} /> : !data ? <LoadingState label="Loading contributions…" /> : data.status !== 'ok' ? <NoGamma reason={data.reason} /> : <>
      <ShareBars rows={rows} measure={measure} />
      <ShareTable rows={rows} measure={measure} others={data.others?.[measure]} />
      {measure === 'signed_gex_proxy' ? <PanelNote>Signed shares can leave 0–100% when components have opposite signs; “% of |total|” always sums to 100%.</PanelNote> : null}
      <QualityWarnings quality={data.quality} />
    </>}
  </Panel>
}

/** 6. One futures contract's gamma by its option expiries. */
function ExpiryContribution() {
  const g = useGamma()
  const [measure, setMeasure] = useState<ContributionMeasure>('gross_gamma_exposure')
  const selected = g.view.kind !== 'aggregate'
  const query = useGammaQuery('gamma-expiry-contributions', selected && g.focus ? { future: g.focus, as_of: g.asOf } : null)
  const data = query.data
  const rows = (data?.expiries ?? []).map(row => ({ id: String(row.expiry_id), label: optionExpiryLabel(row), share: row.measures[measure] }))
  return <Panel
    title={<span className="inline-flex items-center">6 · Expiry Contribution{measure === 'signed_gex_proxy' ? <SignedHint text={CONVENTION_HINT} /> : null}</span>}
    subtitle={selected ? `${g.label(
      data?.future?.contract_rank ?? g.focusRow?.contract_rank,
      g.focus
    )}: gamma by real option expiry (monthly LO and weeklies).` : 'Select one futures contract (View) to split its gamma by option expiry.'}
    actions={selected ? <>
      <UpdatingTag loading={query.loading && data != null} />
      <SegmentedControl
        label="Expiry contribution measure"
        value={measure}
        onChange={setMeasure}
        options={CONTRIBUTION_MEASURES}
      />
    </> : null}
  >
    {!selected ? <NoGamma label="Aggregate CL view: choose Front, 2nd, … or an actual contract above." />
      : query.error ? <ErrorState message={query.error} /> : !data ? <LoadingState label="Loading expiry contributions…" /> : data.status !== 'ok' ? <NoGamma reason={data.reason} /> : <>
        <ShareBars rows={rows} measure={measure} />
        <ShareTable rows={rows} measure={measure} others={data.others?.[measure]} />
        <CoverageLine coverage={data.quality.coverage} label={`${g.code(g.focus)}:`} />
        <QualityWarnings quality={data.quality} />
      </>}
  </Panel>
}

export function GammaCurve() {
  return <div className="space-y-4">
    <TermStructure />
    <div className="grid gap-4 xl:grid-cols-2">
      <ContractContribution />
      <ExpiryContribution />
    </div>
  </div>
}
