import { STOCK_CURRENT } from '../../lib/researchChartStyle'
import { CompactSegmented } from '../Controls'
import { useState } from 'react'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import { ChartSyncGroup } from '@savytskyi/charts/sync'
import { useApi } from '../../hooks/useApi'
import { formatDate } from '../../../shared/lib/format'
import { CONFIRMATION_RANGES, confirmationView, DEFAULT_CONFIRMATION_MODE, DEFAULT_CONFIRMATION_RANGE, stockChanges, type ConfirmationMode, type ConfirmationRange, type ConfirmationRow, type MonthGap, type StockChange } from '../../lib/physicalConfirmation'
import { LISTED_SOURCE_LABEL, preferredListedSource, rollTransitions, spreadGaps, structureRows } from '../../lib/wtiStructure'
import type { GlobalBalance } from '../../../shared/types/marketPulse'
import type { JodiBasket, JodiVintagePoint } from '../../../shared/types/inventoryIntel'

import { BarLegs, Chip, LegendSwatch, Panel, PulsePending, statusLabel, usd, EIA_LINE, LISTED_LINE, ROLL_LINE, GAP_FILL } from './panel'
import { usePanelPulse } from '../../hooks/usePanelPulse'
import { loadStructure, type StructureState } from '../../lib/loadWtiStructure'
import { grouped, signed } from '../../lib/numbers'

// Physical market confirmation (reuses the structure rows, the STEO balance and the JODI basket above) -----------------
const MODELED = '#9085e9'
// Modeled balance = squares (hollow for STEO estimate / forecast); reported stock change = circles.
type MonthTooltipProps = { active?: boolean; payload?: Array<{ payload: ConfirmationRow }> }

function ConfirmationPriceTooltip({ active, payload }: MonthTooltipProps) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-1.5 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">
        {formatDate(row.date)}
        {row.inserted ? <span className="font-normal text-muted"> · no session (monthly marker)</span> : null}
      </p>
      <p>EIA WTI spot (RWTC): <b className="font-mono">{row.spot == null ? 'not published' : usd(row.spot)}</b></p>
      <p className="text-muted">CL1 ({row.listedSource ? LISTED_SOURCE_LABEL[row.listedSource] : 'IBKR'}): {row.cl1 == null ? 'not published' : usd(row.cl1)}{row.cl1Contract ? ` · ${row.cl1Contract}` : ''}</p>
    </div>
  )
}

function ConfirmationSpreadTooltip({ active, payload }: MonthTooltipProps) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-1.5 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{formatDate(row.date)}</p>
      {row.listedSpread != null ? <p>CL1 − CL2 ({row.listedSource ? LISTED_SOURCE_LABEL[row.listedSource] : 'IBKR listed'}{row.legs ? ` ${row.legs[0] ?? '—'} − ${row.legs[1] ?? '—'}` : ''}): <b className="font-mono">{signed(
        row.listedSpread,
        2
      )} $/bbl</b></p> : null}
      {row.archivalSpread != null ? <p>EIA M1 − M2 (archival): <b className="font-mono">{signed(row.archivalSpread, 2)} $/bbl</b></p> : null}
      <BarLegs row={row} />
      {row.missing ? <p className="text-amber">
        {row.missing === 'unpriced' ? `No spread: ${row.listedSource === 'bars' ? row.reason ?? 'a leg has no bar' : 'a listed leg is unpriced'}` : 'No spread observation'}
      </p> : null}
      {row.roll ? <p style={{ color: ROLL_LINE }}>Contract roll{row.rolledFrom ? ` (${row.rolledFrom} → ${row.cl1Contract ?? '—'})` : ''}</p> : null}
    </div>
  )
}

function BalanceMonthTooltip({ active, payload, balance }: MonthTooltipProps & { balance: GlobalBalance | null }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  const month = balance?.months.find(m => m.period === row.month)
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-1.5 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{row.month} · <span className="font-normal text-muted">
        {month ? statusLabel(month.status) : 'no observation'}
      </span></p>
      {month ? <p>Implied balance: <b className="font-mono">{signed(
        month.balance,
        2
      )} mb/d</b> <span className="text-muted">(modeled, production − consumption)</span></p>
        : <p className="text-amber">STEO {balance?.vintage ?? ''} publishes no balance for this month</p>}
      <p className="text-muted">EIA STEO {balance?.vintage ?? '—'}{balance?.released ? ` · released ${formatDate(balance.released)}` : ''}</p>
    </div>
  )
}

function KnownBalanceTooltip({ active, payload }: MonthTooltipProps) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  const release = row.release
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-1.5 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{formatDate(row.date)}</p>
      {release ? <>
        <p>STEO {release.vintage} released {formatDate(release.released ?? '')}</p>
        <p>Implied balance for {release.period}: <b className="font-mono">{signed(
          release.balance,
          2
        )} mb/d</b> <span className="text-muted">(newest reported-history month in that release)</span></p>
      </> : <p className="text-muted">No STEO release on this session</p>}
    </div>
  )
}

function StockMonthTooltip({ active, payload, stocks }: MonthTooltipProps & { stocks: Map<string, StockChange> }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  const change = stocks.get(row.month)
  return (
    <div className="rounded border border-edge bg-panel px-2.5 py-1.5 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{row.month} · <span className="font-normal text-muted">
        {change ? 'reported end-month stocks' : 'no observation'}
      </span></p>
      {change ? <p>Change: <b className="font-mono">{signed(
        change.change,
        1
      )} million bbl</b> <span className="text-muted">({grouped(change.previous)} → {grouped(change.value)})</span></p>
        : <p className="text-amber">The basket has no consecutive-month pair for this month</p>}
      <p className="text-muted">JODI Oil World Database · per-month release date not recorded</p>
    </div>
  )
}

const VINTAGE_EVIDENCE: Record<JodiVintagePoint['evidence'], string> = { web_archive: 'public web-archive capture', local_capture: 'our own download' }
const utcTime = (instant: string) => `${formatDate(instant.slice(0, 10))} ${instant.slice(11, 16)} UTC`

function KnownStockTooltip({ active, payload }: MonthTooltipProps) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  const v = row.stockVintage
  return (
    <div className="max-w-xs rounded border border-edge bg-panel px-2.5 py-1.5 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{formatDate(row.date)}</p>
      {v ? <>
        <p>Basket change for {v.period}: <b className="font-mono">{signed(
          v.change,
          1
        )} million bbl</b> <span className="text-muted">({grouped(v.previous)} → {grouped(v.value)})</span></p>
        <p>Verified vintage · public by {utcTime(v.available_at)} ({VINTAGE_EVIDENCE[v.evidence]})</p>
        <p className="text-muted">Reference month {v.period} · {v.countries.length} countries{v.end_reporting?.basket_share != null ? `, ${v.end_reporting.basket_share.toFixed(1)}% of reported ${v.period} crude stocks` : ''}</p>
        {v.release ? <p className="text-muted">JODI {v.release.id} release, scheduled {formatDate(v.release.scheduled)}{v.release.days_before_scheduled ? `; files dated ${v.release.days_before_scheduled} day${v.release.days_before_scheduled === 1 ? '' : 's'} earlier` : ''} (label only, not used for placement)</p> : null}
        {v.revisions ? <p className="text-muted">Since the previous vintage: {v.revisions.revised} country-months revised, {v.revisions.added} added</p> : null}
        {v.server_dated_files.length ? <p className="text-muted">Annual files {v.server_dated_files[0]}–{v.server_dated_files.at(-1)} accepted on their server date (unchanged since; captured later)</p> : null}
        {/* First sentence only: the basket panel's advice to pick another end month does not apply to a past vintage. */}
        {v.warnings.map(w => <p key={w} className="text-amber">{w.split('. ')[0].replace(/\.?$/, '.')}</p>)}
      </> : <p className="text-muted">No verified JODI vintage first public on this session</p>}
    </div>
  )
}

/**
 * WTI price, CL1 − CL2, the modeled STEO balance and the reported JODI basket crude stock change on one synchronized
 * date axis. Monthly values appear once per month as markers (physicalConfirmation.ts); nothing is interpolated.
 */
function PhysicalConfirmationPanel({ structure, balance, basket }: { structure: StructureState; balance: GlobalBalance | null; basket: JodiBasket | null }) {
  const [range, setRange] = useState<ConfirmationRange>(DEFAULT_CONFIRMATION_RANGE)
  const [mode, setMode] = useState<ConfirmationMode>(DEFAULT_CONFIRMATION_MODE)
  const [sync] = useState(() => new ChartSyncGroup({ spacing: 'calendar' }))
  const title = 'Physical Market Confirmation'
  if (structure.loading) return <Panel
    sources={[
      'pricing',
      'steo',
      'jodi'
    ]}
    id="physical-confirmation"
    title={title}
  >
    <p className="px-4 py-6 text-sm text-muted">Loading WTI price and spread series…</p>
  </Panel>
  const inputs = structure.data?.inputs
  if (!inputs || (!inputs.spot && !inputs.cl1)) return <Panel
    sources={[
      'pricing',
      'steo',
      'jodi'
    ]}
    id="physical-confirmation"
    title={title}
  >
    <p className="px-4 py-6 text-sm text-muted">No WTI price series is published. Run python pricing/sync.py.</p>
  </Panel>
  const crude = basket?.available && basket.product === 'crude' ? basket : null
  const source = preferredListedSource(inputs), sourceLabel = LISTED_SOURCE_LABEL[source]
  const daily = structureRows(inputs, source)
  const jodi = basket?.vintages ?? null
  const { reference: view, known, rows, balanceGaps, stockGaps } = confirmationView(
    mode,
    daily,
    balance,
    stockChanges(crude?.totals ?? []),
    range,
    jodi?.vintages ?? []
  )
  const vintageCountries = [...new Set(known.vintages.map(v => v.countries.length))].sort((a, b) => a - b)
  const unverified = (jodi?.unverified_releases ?? []).filter(r => known.start != null && r.scheduled > known.start && r.scheduled <= (known.end ?? ''))
  const asKnown = mode === 'known'
  const spreadGapAreas = spreadGaps(rows)
  const vertical = rollTransitions(rows).map(r => ({ at: r.date, label: '', color: ROLL_LINE, opacity: 0.5, dash: [3, 3] }))
  const gapArea = (g: Pick<MonthGap, 'x1' | 'x2'>) => ({ from: g.x1, to: g.x2, fill: GAP_FILL, opacity: 0.18 })
  const zero = [{ value: 0, label: '', color: 'rgb(var(--color-muted))' }]
  const category = { kind: 'category' as const, value: 'date', tick: (date: string) => date.slice(0, 7) }
  const caption = 'mb-0.5 flex flex-wrap gap-x-4 text-[10px] uppercase tracking-wider text-muted'
  const missingNote = (label: string, gaps: MonthGap[]) => gaps.length ? `${label}: no observation for ${gaps.map(g => g.period).join(', ')}.` : null
  const notes = asKnown ? [
    !balance?.releases ? 'STEO release history was not loaded; the balance chart is empty in this view.'
      : `STEO balance: ${known.releases.length} release${known.releases.length === 1 ? '' : 's'} in the window, each on the first session on or after its EIA release date.`,
    known.undated.length ? `STEO ${known.undated.map(r => r.vintage).join(', ')}: no recorded release date, not plotted.` : null,
    !jodi?.available ? `JODI basket: ${jodi?.reason ?? 'no vintage index was loaded'}; the stock chart is empty in this view.`
      : `JODI basket: ${known.vintages.length} verified vintage${known.vintages.length === 1 ? '' : 's'} in the window, each on the first session after its source files were proven public${jodi.earliest_verified ? ` (earliest ${utcTime(jodi.earliest_verified)})` : ''}.`,
    unverified.length ? `JODI releases ${unverified[0].id} to ${unverified.at(-1)!.id} (${unverified.length}, official calendar) have no captured source files: their values and countries as first published cannot be reconstructed, so they are not plotted.` : null
  ].filter(Boolean) : [missingNote('STEO balance', view.balanceGaps), missingNote('JODI basket', view.stockGaps)].filter(Boolean)
  return (
    <Panel sources={['pricing', 'steo', 'jodi']} id="physical-confirmation" title={title}
      aside={<div className="flex flex-wrap gap-2">
        <CompactSegmented variant="roomy"
          label="Date alignment"
          value={mode}
          onChange={setMode}
          options={[
            {
              value: 'known',
              label: 'As known to market'
            },
            {
              value: 'reference',
              label: 'Reference month'
            }
          ]}
        />
        <CompactSegmented variant="roomy" label="Date range" value={range} onChange={setRange} options={CONFIRMATION_RANGES.map(value => ({ value, label: `${value}M` }))} />
      </div>}>
      <div className="space-y-1.5 px-4 py-3">
        <p className="text-[11px] text-muted">
          Do WTI moves line up with prompt structure, the modeled global balance and reported stocks? Daily rows from the price chart above; {asKnown
            ? 'each STEO release and each verified JODI vintage is one marker on the first session on or after it became public'
            : 'monthly values are one marker per month'}
          {view.start ? <> · <b className="font-mono text-foreground">{view.start}</b> to <b className="font-mono text-foreground">{view.end}</b></> : null}.
          {asKnown ? null : ' Shaded = no observation.'}
        </p>
        {asKnown ? null : <p className="text-[11px] text-amber">Monthly fundamentals are plotted by observation period, not when traders first knew them.</p>}
        {!crude ? <p className="text-[11px] text-amber">No fixed-basket crude stocks are available{basket && basket.product !== 'crude' ? ` (basket product is ${basket.product})` : ''}; the inventory chart is empty.</p> : null}
        {!balance ? <p className="text-[11px] text-amber">No STEO world balance is available; the balance chart is empty.</p> : null}
        {notes.map(n => <p key={n} className="text-[11px] text-muted">{n}</p>)}
        <figure className="min-w-0">
          <figcaption className={caption}>
            <span>WTI price · USD/bbl</span>
            <LegendSwatch
              color={EIA_LINE}
              label="EIA spot"
            />
            <LegendSwatch
              color={LISTED_LINE}
              label={`CL1 · ${sourceLabel}`}
            />
          </figcaption>
          <div className="h-32"><RowsChart
                                  rows={rows}
                                  height="100%"
                                  legend={false}
                                  x={category}
                                  sync={sync}
                                  hideXTicks
                                  formatAxis={{ left: value => `$${value.toFixed(0)}` }}
                                  series={[
                                    { id: 'spot', value: 'spot', label: 'EIA spot', color: EIA_LINE, width: 1.5 },
                                    { id: 'cl1', value: 'cl1', label: 'CL1', color: LISTED_LINE, width: 1.5 },
                                  ]}
                                  tooltip={row => <ConfirmationPriceTooltip active payload={[{ payload: row }]} />}
                                /></div>
        </figure>
        <figure className="min-w-0">
          <figcaption className={caption}>
            <span>CL1 − CL2 · USD/bbl · + backwardation</span>
            <LegendSwatch
              color={LISTED_LINE}
              label={`Listed · ${sourceLabel}`}
            />
            <LegendSwatch
              color={EIA_LINE}
              label="EIA M1 − M2 archival"
            />
            <LegendSwatch
              color={ROLL_LINE}
              dashed
              label="Contract roll"
            />
          </figcaption>
          <div className="h-24"><RowsChart
                                  rows={rows}
                                  height="100%"
                                  legend={false}
                                  x={category}
                                  sync={sync}
                                  hideXTicks
                                  references={zero}
                                  vertical={vertical}
                                  shading={spreadGapAreas.map(gapArea)}
                                  formatAxis={{ left: value => signed(value, 1) }}
                                  series={[
                                    {
                                      id: 'archivalSpread',
                                      value: 'archivalSpread',
                                      label: 'EIA M1 − M2 archival',
                                      color: EIA_LINE,
                                      width: 1.5,
                                    },
                                    {
                                      id: 'listedSpread',
                                      value: 'listedSpread',
                                      label: 'CL1 − CL2',
                                      color: LISTED_LINE,
                                      width: 1.5,
                                    },
                                  ]}
                                  tooltip={row => <ConfirmationSpreadTooltip active payload={[{ payload: row }]} />}
                                /></div>
        </figure>
        <figure className="min-w-0">
          <figcaption className={caption}>
            <span><Chip
              label="Modeled"
              tone="neutral"
              title="World production minus world consumption; not measured inventory change"
            /> Global implied balance · mb/d · {asKnown ? 'each release on its release date' : `STEO ${balance?.vintage ?? '—'}`}</span>
            {asKnown ? <span><i
              className="mr-1 inline-block h-2 w-2 align-middle"
              style={{ background: MODELED }}
            />Release's newest reported-history month</span> : <>
              <span><i className="mr-1 inline-block h-2 w-2 align-middle" style={{ background: MODELED }} />STEO reported history</span>
              <span><i className="mr-1 inline-block h-2 w-2 border align-middle" style={{ borderColor: MODELED }} />STEO estimate / forecast</span>
            </>}
          </figcaption>
          <div className="h-24"><RowsChart
                                  rows={rows}
                                  height="100%"
                                  legend={false}
                                  x={category}
                                  sync={sync}
                                  hideXTicks
                                  references={zero}
                                  shading={balanceGaps.map(gapArea)}
                                  formatAxis={{ left: value => signed(value, 1) }}
                                  series={[
                                    {
                                      id: 'balanceHistorical',
                                      value: 'balanceHistorical',
                                      label: 'Reported history',
                                      kind: 'bar',
                                      stack: 'balance',
                                      maxBarWidth: 6,
                                      color: MODELED,
                                      opacity: 0.9,
                                    },
                                    {
                                      id: 'balanceForecast',
                                      value: 'balanceForecast',
                                      label: 'Estimate / forecast',
                                      kind: 'bar',
                                      stack: 'balance',
                                      maxBarWidth: 6,
                                      color: MODELED,
                                      opacity: 0.35,
                                    },
                                    {
                                      id: 'historicalMarker',
                                      value: 'balanceHistorical',
                                      label: 'Reported history',
                                      kind: 'scatter',
                                      color: MODELED,
                                      dots: { shape: 'square', radius: 3 },
                                    },
                                    {
                                      id: 'forecastMarker',
                                      value: 'balanceForecast',
                                      label: 'Estimate / forecast',
                                      kind: 'scatter',
                                      color: MODELED,
                                      dots: { shape: 'square', radius: 3, fill: 'rgb(var(--color-panel))', stroke: MODELED },
                                    },
                                  ]}
                                  tooltip={row =>
                                    asKnown ? (
                                      <KnownBalanceTooltip active payload={[{ payload: row }]} />
                                    ) : (
                                      <BalanceMonthTooltip balance={balance} active payload={[{ payload: row }]} />
                                    )
                                  }
                                /></div>
        </figure>
        <figure className="min-w-0">
          <figcaption className={caption}>
            <span><Chip
              label="Reported"
              tone="neutral"
              title="Change in JODI closing stocks of one fixed set of countries"
            /> Basket crude stock change · million bbl/month · {asKnown
              ? (vintageCountries.length ? `${vintageCountries.join('–')} countries per vintage` : 'no verified vintage')
              : crude ? `${crude.countries.length} countries` : '—'}</span>
            <span><i className="mr-1 inline-block h-2 w-2 rounded-full align-middle" style={{ background: STOCK_CURRENT }} />Build above zero, draw below</span>
          </figcaption>
          {asKnown ? known.vintages.length
            ? <p className="text-[11px] text-muted">Each point is one verified vintage: the basket rebuilt from the JODI files as first captured, with that release's
              countries and values (later revisions are not applied), drawn on the first session after the files were
              proven public. The reference month it describes is in the tooltip.</p>
            : <p className="text-[11px] text-amber">No verified JODI vintage in this window{jodi?.earliest_verified ? `: captured releases start ${utcTime(jodi.earliest_verified)}` : ''}. Earlier releases have no captured source files, so their first-published values and countries cannot be
              reconstructed. Switch to Reference month to see today's revised values by observation period.</p>
            : null}
          <div className="h-28"><RowsChart
                                  rows={rows}
                                  height="100%"
                                  legend={false}
                                  x={category}
                                  sync={sync}
                                  references={zero}
                                  shading={stockGaps.map(gapArea)}
                                  formatAxis={{ left: value => signed(value, 0) }}
                                  series={[
                                    {
                                      id: 'stockChange',
                                      value: 'stockChange',
                                      label: 'Stock change',
                                      kind: 'bar',
                                      maxBarWidth: 2,
                                      color: STOCK_CURRENT,
                                    },
                                    {
                                      id: 'stockMarker',
                                      value: 'stockChange',
                                      label: 'Stock change',
                                      kind: 'scatter',
                                      color: STOCK_CURRENT,
                                      dots: { radius: 3.5, stroke: 'rgb(var(--color-panel))', width: 1 },
                                    },
                                  ]}
                                  tooltip={row =>
                                    asKnown ? (
                                      <KnownStockTooltip active payload={[{ payload: row }]} />
                                    ) : (
                                      <StockMonthTooltip stocks={view.stocks} active payload={[{ payload: row }]} />
                                    )
                                  }
                                /></div>
          <p className="text-right text-[10px] uppercase tracking-wider text-muted">
            X-axis: trading date · {asKnown ? 'monthly values at their release date' : 'monthly values at their reference month, not their release date'}
          </p>
        </figure>
      </div>
      <p className="border-t border-edge px-4 py-2 text-[10px] text-muted">
        Price and spread: EIA RWTC and M1 − M2 archival, and listed CL1 / CL2 from {source === 'bars' ? 'IBKR historical daily bar closes (pricing/futures_history.py; not settlements)' : 'IBKR settlements (pricing/contracts.py)'}, as in the WTI chart above; a session without a value stays a gap.
        {asKnown ? <>
          Balance: world production − consumption, modeled rather than measured; each EIA STEO release's value for its
          newest reported-history month, drawn on the first session on or after the release date in the STEO archive
          index. Later revisions appear only on their own release dates.
          Stocks: JODI fixed-country crude basket as published in each captured release (jodi/vintages.py),
          month-on-month change of its newest end month, drawn on the first session after the release's annual files
          were proven public by a web-archive or our own capture. Calendar and server dates are shown but never used
          for placement; releases without captured files are not plotted. Descriptive only; no score or signal.
        </> : <>
          Balance: EIA STEO {balance?.vintage ?? '—'}{balance?.released ? ` (released ${formatDate(balance.released)})` : ''}, world production − consumption, one release, modeled rather than measured.
          Stocks: JODI fixed-country crude basket{crude ? ` (${crude.start} to ${crude.end})` : ''}, month-on-month change of end-month closing stocks, consecutive months only; JODI revises past months.
          Monthly values are aligned to their reference month: each is drawn once, on the first session on or after
            the 15th of the month it describes (else its last session), though it was published later and the STEO values come from the {balance?.vintage ?? '—'} release. Descriptive, not a point-in-time backtest; no score or signal.
        </>}
      </p>
    </Panel>
  )
}

export function PulsePhysicalConfirmationPanel() {
  const pulse = usePanelPulse()
  const structure = useApi(loadStructure, [])
  if (pulse.loading) return <PulsePending title="Physical Market Confirmation" id="physical-confirmation" error={null} />
  if (!pulse.data) return <PulsePending
    title="Physical Market Confirmation"
    id="physical-confirmation"
    error={pulse.error ?? 'No Market Pulse summary available'}
  />
  return <PhysicalConfirmationPanel structure={structure} balance={pulse.data.globalBalance ?? null} basket={pulse.data.internationalInventories ?? null} />
}
