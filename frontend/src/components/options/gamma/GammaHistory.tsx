import { useState } from 'react'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { SegmentedControl } from '../../Controls'
import { ErrorState, LoadingState } from '../../LoadingState'
import { CALL_COLOR, fmtPrice, fmtStrike, fmtUsd, PUT_COLOR } from '../../../lib/optionsFlow'
import { CONVENTION_HINT, fmtGex, historyParams, rankShort, segmentByContract, wallRows, type HistoryBasis } from '../../../lib/optionsGamma'
import type { GammaFlipHistoryResponse, GammaSeriesResponse } from '../../../../shared/types/optionsGamma'
import { Panel, UpdatingTag } from '../OptionsShared'
import { useGamma } from './GammaContext'
import { NoGamma, PanelNote, QualityWarnings, ROLL_COLOR, SignedHint, TipRow, tooltipBox, useGammaQuery } from './GammaShared'

const PRICE_COLOR = '#e2e8f0'
const FLIP_COLOR = '#f5b942'
const GROSS_COLOR = '#a78bfa'
const SIGNED_COLOR = '#37d39a'

type LineSpec = {
  key: string;
  name: string;
  color: string;
  dash?: string;
  width?: number;
  step?: boolean;
  format: (value: number | null) => string;
  axis?: 'left' | 'right'
}
type Row = Record<string, unknown> & { trading_date: string; contract: string }

function HistoryTooltip({ active, payload, lines, code }: {
  active?: boolean;
  payload?: Array<{ payload: Row }>;
  lines: LineSpec[];
  code: (local: string) => string
}) {
  const row = active && payload?.[0]?.payload
  if (!row) return null
  return <div className={tooltipBox}>
    <p className="mb-1 font-medium text-foreground">{row.trading_date} · {code(row.contract)}{row.roll_event ? <span className="text-amber"> · roll</span> : null}</p>
    {lines.map(line => <TipRow
      key={line.key}
      label={<span className="flex items-center gap-1.5">
        <span
          className="h-0.5 w-3"
          style={{ background: line.color }}
        />
        {line.name}
      </span>}
      value={line.format(typeof row[line.key] === 'number' ? row[line.key] as number : null)}
    />)}
  </div>
}

/** Date-axis line chart with roll markers (rank view) between contracts. */
function HistoryChart({ rows, lines, rolls, yFormat, label, code, height = 280 }: {
  rows: Row[];
  lines: LineSpec[];
  rolls: GammaSeriesResponse['roll_markers'];
  yFormat: (value: number) => string;
  label: string;
  code: (local: string) => string;
  height?: number
}) {
  // One line per contract segment: values are never joined across a roll.
  const { rows: data, segments } = segmentByContract(rows, lines.map(line => line.key))
  const sparse = rows.length < 8
  // A contract with one point (e.g. the day of a roll) has no line to draw: show its dot.
  const lengths = Array.from({ length: segments }, (_, segment) => data.filter(row => row[`${lines[0]?.key}#${segment}`] !== undefined).length)
  return <div style={{ height }} className="w-full" role="img" aria-label={label}>
    <RowsChart
      rows={data}
      height={'100%'}
      x={{ kind: 'category', value: 'trading_date', tick: (value: string) => value.slice(5) }}
      formatAxis={{ left: yFormat }}
      domain={{ left: ['auto', 'auto'] }}
      legend={true}
      vertical={[
        ...rolls.map(roll => ({
          at: roll.trading_date,
          color: ROLL_COLOR,
          dash: parseChartDash('4 3'),
          label: `Roll ${code(roll.old_contract)} → ${code(roll.new_contract)}`,
        })),
      ]}
      series={[
        ...lines.flatMap(line =>
          Array.from({ length: segments }, (_, segment) => ({
            id: `${line.key}#${segment}`,
            value: `${line.key}#${segment}`,
            label: line.name,
            color: line.color,
            width: line.width ?? 1.8,
            dash: parseChartDash(line.dash),
            dots: sparse || lengths[segment] === 1 ? { radius: 3 } : undefined,
            interpolation: line.step ? ('step-after' as const) : ('linear' as const),
            legend: (segment === 0 ? 'line' : 'none') !== 'none',
          }))
        ),
      ]}
      tooltip={(row, _label, entries) => (
        <HistoryTooltip lines={lines} code={code} active payload={rowTooltipEntries(row, entries)} />
      )}
    />
  </div>
}

function ShortHistory({ points, basis }: { points: number; basis: string }) {
  return points < 3 ? <p className="text-[11px] text-amber">Only {points} trading date{points === 1 ? '' : 's'} in this {basis} history so far: it starts when the options collector started.</p> : null
}

type GexKey = 'gross_gamma_exposure' | 'signed_gex_proxy' | 'call_gross_gamma_exposure' | 'put_gross_gamma_exposure'
const GEX_LINES: Array<{ key: GexKey; label: string; color: string; dash?: string }> = [
  { key: 'gross_gamma_exposure', label: 'Gross Gamma', color: GROSS_COLOR },
  { key: 'signed_gex_proxy', label: 'Signed GEX Proxy', color: SIGNED_COLOR },
  { key: 'call_gross_gamma_exposure', label: 'Call Gamma', color: CALL_COLOR, dash: '5 3' },
  { key: 'put_gross_gamma_exposure', label: 'Put Gamma', color: PUT_COLOR, dash: '5 3' }
]

/** 7-9. Historical GEX, gamma flip proxy and walls for one actual contract or a rolling rank. */
export function GammaHistory() {
  const g = useGamma()
  const [basis, setBasis] = useState<HistoryBasis>(g.view.kind === 'contract' ? 'contract' : 'rolling')
  const [shown, setShown] = useState<GexKey[]>(GEX_LINES.map(line => line.key))
  const rank = g.view.kind === 'rank' ? g.view.rank : g.view.kind === 'contract' ? g.focusRow?.contract_rank ?? 1 : 1
  const end = g.snapshotDate
  const params = historyParams(basis, rank, g.focus)
  const series = useGammaQuery('gamma-series', params ? { ...params, end } : null)
  const flips = useGammaQuery('gamma-flip-history', params ? { ...params, end } : null)
  const code = (local: string) => g.code(local)
  const basisLabel = basis === 'rolling' ? `rolling ${rankShort(rank)}` : g.code(g.focus)
  const basisOptions = [
    {
      value: 'rolling' as const,
      label: `Rolling · ${rankShort(rank)}`
    },
    {
      value: 'contract' as const,
      label: `Contract · ${g.code(g.focus)}`
    }
  ]

  const s: GammaSeriesResponse | null = series.data
  const f: GammaFlipHistoryResponse | null = flips.data
  const seriesRows = (s?.points ?? []) as unknown as Row[]
  const flipRows = (f?.points ?? []) as unknown as Row[]
  const walls = wallRows(s?.points ?? []) as unknown as Row[]
  const rolls = s?.roll_markers ?? []

  const gexLines: LineSpec[] = GEX_LINES.filter(line => shown.includes(line.key)).map(line => ({
    key: line.key, name: line.label, color: line.color, dash: line.dash, format: value => fmtGex(value, line.key === 'signed_gex_proxy')
  }))
  const flipLines: LineSpec[] = [
    { key: 'future_price', name: 'Futures price', color: PRICE_COLOR, width: 2.2, format: fmtPrice },
    { key: 'gamma_flip_proxy', name: 'Gamma flip proxy', color: FLIP_COLOR, dash: '6 3', format: fmtPrice }
  ]
  const wallLines: LineSpec[] = [
    { key: 'future_price', name: 'Futures price', color: PRICE_COLOR, width: 2.2, format: fmtPrice },
    { key: 'call_wall', name: 'Call gamma wall', color: CALL_COLOR, step: true, format: value => value == null ? '—' : fmtStrike(value) },
    { key: 'put_wall', name: 'Put gamma wall', color: PUT_COLOR, step: true, format: value => value == null ? '—' : fmtStrike(value) },
    {
      key: 'largest_gross_gamma_strike',
      name: 'Largest gamma strike',
      color: GROSS_COLOR,
      step: true,
      dash: '4 3',
      format: value => value == null ? '—' : fmtStrike(value)
    }
  ]

  const status = (query: { error: string | null; data: { status: string; reason?: string | null } | null }, loading: string) =>
    query.error ? <ErrorState message={query.error} /> : !params ? <NoGamma reason="No contract selected." /> : !query.data ? <LoadingState label={loading} />
      : query.data.status !== 'ok' ? <NoGamma reason={query.data.reason} /> : null
  const basisControl = <SegmentedControl label="History basis" value={basis} onChange={setBasis} options={basisOptions} />
  const rollNote = basis === 'rolling'
    ? <PanelNote>Rolling view: each date shows whichever contract was {rankShort(rank).toLowerCase()} at that snapshot. Dashed amber lines mark rolls; changes are never differenced across them.</PanelNote>
    : <PanelNote>Contract view: {g.code(g.focus)} through its life; its rank changes as nearer contracts expire.</PanelNote>

  return <div className="space-y-4">
    <Panel
      title={<span className="inline-flex items-center">7 · Historical GEX<SignedHint text={CONVENTION_HINT} /></span>}
      subtitle={`Gamma through time, ${basisLabel}, latest snapshot per trading date. USD of delta notional per 1% move.`}
      actions={<><UpdatingTag loading={series.loading && s != null} />{basisControl}
        <div className="flex flex-wrap gap-1" role="group" aria-label="Historical GEX series">
          {GEX_LINES.map(line => <button key={line.key} type="button" aria-pressed={shown.includes(line.key)}
            onClick={() => setShown(value => value.includes(line.key) ? value.filter(item => item !== line.key) : [...value, line.key])}
            className={`rounded-md border border-edge px-2 py-1 text-[11px] ${shown.includes(line.key) ? 'bg-edge text-white' : 'text-muted'}`}>
            <span className="mr-1 inline-block h-0.5 w-3 align-middle" style={{ background: line.color }} />{line.label}</button>)}
        </div></>}
    >
      {status(series, 'Loading gamma history…') ?? <>
        <ShortHistory points={seriesRows.length} basis={basisLabel} />
        <HistoryChart rows={seriesRows} lines={gexLines} rolls={rolls} yFormat={value => fmtUsd(value)} label="Gamma exposure through time" code={code} />
        {rollNote}
        <QualityWarnings quality={s?.quality} />
      </>}
    </Panel>
    <div className="grid gap-4 xl:grid-cols-2">
      <Panel title={<span className="inline-flex items-center">8 · Historical Gamma Flip<SignedHint text={CONVENTION_HINT} /></span>}
        subtitle={`Futures price vs the gamma flip proxy (zero of the static-IV signed GEX profile, Calls + / Puts −), ${basisLabel}.`}
        actions={<UpdatingTag loading={flips.loading && f != null} />}>
        {status(flips, 'Loading gamma flip history…') ?? <>
          <ShortHistory points={flipRows.length} basis={basisLabel} />
          <HistoryChart
            rows={flipRows}
            lines={flipLines}
            rolls={f?.roll_markers ?? []}
            yFormat={value => fmtPrice(value)}
            label="Futures price and gamma flip proxy through time"
            code={code}
          />
          {flipRows.some(row => row.gamma_flip_proxy == null) ? <PanelNote>Gaps: no zero crossing within the price grid on that date.</PanelNote> : null}
          <QualityWarnings quality={f?.quality} />
        </>}
      </Panel>
      <Panel title="9 · Wall History" subtitle={`Futures price, call / put gamma walls and the largest gamma strike, ${basisLabel}.`}
        actions={<UpdatingTag loading={series.loading && s != null} />}>
        {status(series, 'Loading wall history…') ?? <>
          <ShortHistory points={walls.length} basis={basisLabel} />
          <HistoryChart
            rows={walls}
            lines={wallLines}
            rolls={rolls}
            yFormat={value => fmtPrice(value)}
            label="Futures price and gamma walls through time"
            code={code}
          />
        </>}
      </Panel>
    </div>
  </div>
}
