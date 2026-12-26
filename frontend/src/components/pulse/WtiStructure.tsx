import { CompactSegmented } from '../Controls'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import { ChartSyncGroup } from '@savytskyi/charts/sync'
import { useApi } from '../../hooks/useApi'
import { formatDate } from '../../../shared/lib/format'
import { hasBars, LISTED_SOURCE_LABEL, preferredListedSource, rollTransitions, spreadCoverage, spreadGaps, STRUCTURE_RANGES, structureLabel, structureRows, windowRows, type ListedSource, type StructureRange, type StructureRow } from '../../lib/wtiStructure'
import { MATURITY_NOTATION } from '../../lib/forwardCurve'

import { BarLegs, LegendSwatch, Panel, usd, EIA_LINE, LISTED_LINE, ROLL_LINE, GAP_FILL } from './panel'
import { loadStructure, type StructureState } from '../../lib/loadWtiStructure'
import { signed } from '../../lib/numbers'

// WTI price vs futures structure (published /api/pricing series; pricing/contracts.py and pricing/futures_history.py ranks,
// legs and rolls) --------------------------------------------------------------------------------------------------------
// Colour follows the source family in both charts (validated for the dark surface): EIA blue, IBKR listed contracts orange.
function PriceTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: StructureRow }> }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{formatDate(row.date)}</p>
      <p>WTI spot (EIA RWTC): <b className="font-mono">{row.spot == null ? 'not published' : usd(row.spot)}</b></p>
      <p className="text-muted">CL1 {row.listedSource === 'bars' ? 'bar close' : 'settlement'}: {row.cl1 == null ? (row.cl1Contract ? 'unpriced' : '—') : usd(row.cl1)}{row.cl1Contract ? ` · ${row.cl1Contract}` : ''}</p>
    </div>
  )
}

/** CL1 / CL2 bar closes with their contracts and last trade days (bar-close rows only). */
function SpreadTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: StructureRow }> }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  const value = row.listedSpread ?? row.archivalSpread
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{formatDate(row.date)}</p>
      {row.listedSpread != null ? <p>CL1 − CL2 ({row.listedSource ? LISTED_SOURCE_LABEL[row.listedSource] : 'listed'}): <b className="font-mono">{signed(
        row.listedSpread,
        2
      )} $/bbl</b></p> : null}
      {row.archivalSpread != null ? <p>EIA M1 − M2 (archival): <b className="font-mono">{signed(row.archivalSpread, 2)} $/bbl</b></p> : null}
      {value != null ? <p className="text-muted">
        {structureLabel(value) === 'backwardation' ? 'Backwardation (prompt above next)' : structureLabel(value) === 'contango' ? 'Contango (prompt below next)' : 'Flat'}
      </p> : null}
      {row.listedSource === 'bars' ? <BarLegs row={row} />
        : row.legs ? <p className="text-muted">Contracts: <span className="font-mono">{row.legs[0] ?? '—'} − {row.legs[1] ?? '—'}</span></p>
        : row.archivalSpread != null ? <p className="text-muted">EIA rank series: contract identity not published</p> : null}
      {row.missing === 'unpriced' ? <p className="text-amber">No spread: {row.listedSource === 'bars' ? row.reason ?? 'a leg has no bar this session' : 'a listed leg has no settlement this session'}</p> : null}
      {row.missing === 'no_observation' ? <p className="text-amber">No spread observation from either source</p> : null}
      {row.roll ? <p style={{ color: ROLL_LINE }}>Contract roll on this session{row.rolledFrom ? ` (${row.rolledFrom} → ${row.cl1Contract ?? '—'})` : ''}</p> : null}
    </div>
  )
}

function WtiStructurePanel({ loaded }: { loaded: StructureState }) {
  const [range, setRange] = useState<StructureRange>('6M')
  const [withCl1, setWithCl1] = useState(true)
  const [chosenSource, setSource] = useState<ListedSource | null>(null)
  const [zoom, setZoom] = useState<[string, string] | null>(null)
  const [sync] = useState(() => new ChartSyncGroup({ spacing: 'calendar' }))
  const title = 'WTI Price vs Futures Structure'
  if (loaded.loading) return <Panel
    sources={[
      'pricing',
      'ibkr_futures_history'
    ]}
    id="wti-structure"
    title={title}
  >
    <p className="px-4 py-6 text-sm text-muted">Loading WTI spot and CL futures series…</p>
  </Panel>
  const inputs = loaded.data?.inputs
  if (!inputs || (!inputs.spot && !inputs.cl1)) return <Panel
    sources={[
      'pricing',
      'ibkr_futures_history'
    ]}
    id="wti-structure"
    title={title}
  >
    <p className="px-4 py-6 text-sm text-muted">No WTI price series is published{loaded.error ? ` (${loaded.error})` : ''}. Run python pricing/sync.py.</p>
  </Panel>
  const barsAvailable = hasBars(inputs)
  const source: ListedSource = chosenSource === 'bars' && !barsAvailable ? 'settlement' : chosenSource ?? preferredListedSource(inputs)
  const sourceLabel = LISTED_SOURCE_LABEL[source]
  const windowed = windowRows(structureRows(inputs, source), range)
  const rows = zoom ? windowed.filter(r => r.date >= zoom[0] && r.date <= zoom[1]) : windowed
  const coverage = spreadCoverage(rows)
  const gaps = spreadGaps(rows)
  const rolls = rollTransitions(rows)
  const dates = new Set(rows.map(r => r.date))
  const cutoff = inputs.archival?.latestDate ?? null
  const showCutoff = !!cutoff && dates.has(cutoff) && rows.at(-1)!.date > cutoff
  const sparse = (key: 'listedSpread' | 'archivalSpread' | 'cl1') => rows.filter(r => r[key] != null).length <= 60
  const vertical = [
    ...rolls.map(r => ({ at: r.date, label: '', color: ROLL_LINE, dash: [3, 3] })),
    ...(showCutoff ? [{ at: cutoff!, label: '', color: EIA_LINE, opacity: 0.6, dash: [1, 3] }] : []),
  ]
  const zoomToRows = (first: StructureRow, last: StructureRow) => setZoom([first.date, last.date])
  const pct = Math.round(coverage.share * 100)
  const aside = (
    <div className="flex flex-wrap items-center gap-2">
      <CompactSegmented variant="roomy"
        label="Date range"
        value={range}
        onChange={value => {
          setRange(value)
          setZoom(null)
        }}
        options={STRUCTURE_RANGES.map(value => ({
          value,
          label: value
        }))}
      />
      <CompactSegmented variant="roomy" label="Price series" value={withCl1 ? 'both' : 'spot'} onChange={value => setWithCl1(value === 'both')}
        options={[{ value: 'spot', label: 'EIA spot' }, { value: 'both', label: 'Spot + CL1' }]} />
      {barsAvailable ? <CompactSegmented variant="roomy" label="Listed CL1 / CL2 source" value={source} onChange={value => {
        setSource(value)
        setZoom(null)
      }}
        options={[{ value: 'bars', label: 'Bar close' }, { value: 'settlement', label: 'Settlement' }]} /> : null}
      {zoom ? <button
        type="button"
        onClick={() => setZoom(null)}
        className="rounded-md border border-edge px-2 py-1 text-[11px] text-accent-text hover:bg-accent/10"
      >Reset zoom</button> : null}
    </div>
  )
  return (
    <Panel sources={['pricing', 'ibkr_futures_history']} id="wti-structure" title={title} aside={aside}>
      <div className="space-y-2 px-4 py-3">
        <p className="text-[11px] text-muted">
          Is a WTI move accompanied by stronger or weaker prompt backwardation? CL1 − CL2 above zero = backwardation, below zero = contango.
          {' '}{rows.length ? <>Showing <b className="font-mono text-foreground">
            {rows[0].date}
          </b> to <b className="font-mono text-foreground">
              {rows.at(-1)!.date}
            </b>{zoom ? ' (zoomed)' : ''}.</> : null}
          {' '}Drag across either chart to zoom.
        </p>
        {loaded.data!.errors.map(e => <p key={e} className="text-[11px] text-amber">Not loaded: {e}</p>)}
        {coverage.valid === 0 ? <p className="text-[11px] text-amber">No valid CL1 − CL2 observation in this range ({coverage.sessions} sessions). The spread chart is empty; nothing is derived from other contracts.</p>
          : !coverage.sufficient ? <p className="text-[11px] text-amber">Insufficient spread coverage: valid CL1 − CL2 on {coverage.valid} of {coverage.sessions} sessions ({pct}%)
            {' '}· archival EIA {coverage.archival} · {sourceLabel} {coverage.listed}. Gaps are shown as gaps, not bridged.</p> : null}
        <figure className="min-w-0">
          <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
            <span>WTI price · USD/bbl</span>
            <LegendSwatch color={EIA_LINE} label="EIA WTI Cushing spot (RWTC)" />
            {withCl1 ? <LegendSwatch color={LISTED_LINE} label={`CL1 · ${sourceLabel}`} /> : null}
          </figcaption>
          <div className="h-56 select-none">
            <RowsChart
              rows={rows}
              height="100%"
              legend={false}
              sync={sync}
              hideXTicks
              x={{ kind: 'category', value: 'date' }}
              vertical={vertical}
              onDragRange={zoomToRows}
              formatAxis={{ left: value => `$${value.toFixed(0)}` }}
              series={[
                { id: 'spot', value: 'spot', label: 'EIA WTI spot', color: EIA_LINE },
                ...(withCl1
                  ? [
                      {
                        id: 'cl1',
                        value: 'cl1',
                        label: `CL1 ${source === 'bars' ? 'bar close' : 'settlement'}`,
                        color: LISTED_LINE,
                        dots: sparse('cl1') ? { radius: 2.5 } : undefined,
                      },
                    ]
                  : []),
              ]}
              tooltip={row => <PriceTooltip active payload={[{ payload: row }]} />}
            />
          </div>
        </figure>
        <figure className="min-w-0">
          <figcaption className="mb-1 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted">
            <span>CL1 − CL2 · USD/bbl · + backwardation / − contango</span>
            <span className="normal-case tracking-normal" data-testid="maturity-notation">{MATURITY_NOTATION}</span>
            <LegendSwatch color={LISTED_LINE} label={`Listed CL1 − CL2 · ${sourceLabel}`} />
            <LegendSwatch color={EIA_LINE} label="EIA M1 − M2 archival rank spread" />
            <span><i className="mr-1 inline-block h-2 w-3 rounded-sm align-middle" style={{ background: GAP_FILL, opacity: 0.35 }} />No valid spread</span>
            <LegendSwatch color={ROLL_LINE} dashed label="Contract roll" />
          </figcaption>
          <div className="h-48 select-none">
            <RowsChart
              rows={rows}
              height="100%"
              legend={false}
              sync={sync}
              x={{
                kind: 'category',
                value: 'date',
                tick: value => (range === '3Y' || range === '1Y' ? value.slice(0, 7) : value.slice(5)),
              }}
              vertical={vertical}
              onDragRange={zoomToRows}
              formatAxis={{ left: value => signed(value, 1) }}
              references={[{ value: 0, label: '', color: 'rgb(var(--color-muted))' }]}
              shading={gaps.map(gap => ({
                from: gap.x1,
                to: gap.x2,
                fill: GAP_FILL,
                opacity: gap.kind === 'unpriced' ? 0.28 : 0.18,
              }))}
              series={[
                {
                  id: 'archivalSpread',
                  value: 'archivalSpread',
                  label: 'EIA M1 − M2',
                  color: EIA_LINE,
                  dots: sparse('archivalSpread') ? { radius: 2.5 } : undefined,
                },
                {
                  id: 'listedSpread',
                  value: 'listedSpread',
                  label: 'CL1 − CL2',
                  color: LISTED_LINE,
                  dots: sparse('listedSpread') ? { radius: 2.5 } : undefined,
                },
              ]}
              tooltip={row => <SpreadTooltip active payload={[{ payload: row }]} />}
            />
          </div>
        </figure>
        {gaps.length ? <p className="text-[11px] text-muted">Spread gaps: {gaps.slice().sort((a, b) => b.sessions - a.sessions).slice(0, 4).map(g =>
          `${g.from === g.to ? g.from : `${g.from} – ${g.to}`} (${g.sessions} session${g.sessions === 1 ? '' : 's'}, ${g.kind === 'unpriced' ? 'listed leg unpriced' : 'no observation'})`).join(' · ')}
          {gaps.length > 4 ? ` · ${gaps.length - 4} more` : ''}</p> : null}
        {rolls.length ? <p className="text-[11px] text-muted">Rolls: {rolls.map(r => `${r.date} ${r.from ?? '—'} → ${r.to ?? '—'}${r.legs ? ` (spread ${r.legs[0] ?? '—'} − ${r.legs[1] ?? '—'})` : ''}`).join(' · ')}</p> : null}
      </div>
      <p className="border-t border-edge px-4 py-2 text-[10px] text-muted">
        Price: EIA WTI Cushing spot (RWTC{inputs.spot?.latestDate ? `, latest ${inputs.spot.latestDate}` : ''}) is the reference; the optional CL1 overlay is the rank-1 listed contract&apos;s
        {source === 'bars' ? ' IBKR historical daily bar close (TRADES, not a settlement)' : ' final settlement'}{(source === 'bars' ? inputs.bars : inputs.cl1)?.latestDate ? ` (latest ${(source === 'bars' ? inputs.bars : inputs.cl1)!.latestDate})` : ''}.
        {' '}Spread: EIA M1 − M2 rolling-rank archive{cutoff ? ` ends ${cutoff}` : ''}, with no published contract identity or roll dates;
        {source === 'bars'
          ? ` listed CL1 − CL2 is the bar-close spread of pricing/futures_history.py (contracts ranked by delivery month per CME session, proven sessions only${inputs.bars?.points[0] ? `, from ${inputs.bars.points[0].date}` : ''}), with its actual contracts, last trade days and roll flags.`
          : ' listed CL1 − CL2 uses the actual contracts and roll flags of pricing/contracts.py (final settlements only, no intraday quotes).'}
        {' '}One listed source is shown at a time, so bar closes and settlements are never mixed; the EIA and listed spreads are never joined, and sessions
        without a valid spread stay empty. Levels across a roll are not returns. Descriptive only; no signal.
        {' '}<Link
          to="/pricing"
          className="text-accent-text hover:underline"
        >Pricing</Link> · <Link
          to="/market-structure"
          className="text-accent-text hover:underline"
        >Market Structure</Link>
      </p>
    </Panel>
  )
}

export function PulseWtiStructurePanel() {
  const structure = useApi(loadStructure, [])
  return <WtiStructurePanel loaded={structure} />
}
