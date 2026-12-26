import { SegmentedControl } from '../../Controls'
import { fmtPrice, utcMinute } from '../../../lib/optionsFlow'
import { GAMMA_COMPARE_LABELS, GAMMA_RANKS, GAMMA_SCENARIOS, gammaExpiryKey, gammaViewKey, optionExpiryLabel, parseGammaExpiry, parseGammaView, rankShort, type GammaCompareChoice } from '../../../lib/optionsGamma'
import { UpdatingTag } from '../OptionsShared'
import { useGamma } from './GammaContext'
import { CoverageLine, QualityWarnings, SignedHint, useGammaQuery } from './GammaShared'

const select = 'w-full min-w-0 max-w-full truncate rounded border border-edge bg-ink px-2 py-1.5 text-xs text-foreground sm:w-auto'
const fieldLabel = 'flex min-w-0 max-w-full flex-col gap-1 text-[10px] font-semibold uppercase tracking-[0.14em] text-muted'

/** Gamma page selectors: view, option expiry, snapshot, comparison and the positioning scenario. */
export function GammaFilters() {
  const g = useGamma()
  const rows = g.contracts?.contracts ?? []
  // Snapshot dates come from the rolling front series (one point per trading date with a full-chain run).
  const dates = useGammaQuery('gamma-series', { rank: 1 })
  const snapshotDates = [...new Set((dates.data?.points ?? []).map(point => point.trading_date))].reverse()
  const quality = g.contracts?.quality
  const today = new Date().toISOString().slice(0, 10)
  const focusLabel = g.focusRow ? g.label(g.focusRow.contract_rank, g.focusRow.contract) : g.focus ? g.code(g.focus) : null

  return <section className="z-20 space-y-2 rounded-xl border border-edge bg-panel/95 p-3 backdrop-blur lg:sticky lg:top-[104px]" aria-label="Gamma filters">
    <div className="grid gap-3 sm:flex sm:flex-wrap sm:items-end">
      <label className={fieldLabel}>View
        <select className={select} value={gammaViewKey(g.view)} onChange={event => g.set('view', parseGammaView(event.target.value))}>
          <option value="all">Aggregate CL</option>
          <optgroup label="Rank at snapshot">
            {GAMMA_RANKS.map(rank => {
              const row = rows.find(item => item.contract_rank === rank)
              return <option key={rank} value={`r${rank}`}>{rankShort(rank)}{row ? ` · ${g.code(row.contract)}` : ''}</option>
            })}
          </optgroup>
          <optgroup label="Actual contract">
            {rows.map(row => <option
              key={row.contract}
              value={`c:${row.contract}`}
            >
              {g.code(row.contract)}
              {row.status !== 'ok' ? ' · no options data' : ''}
            </option>)}
            {g.view.kind === 'contract' && !rows.some(row => row.contract === g.focus) ? <option value={gammaViewKey(g.view)}>{g.code(g.focus)}</option> : null}
          </optgroup>
        </select>
      </label>
      <label className={fieldLabel}>Option expiry
        <select className={select} value={gammaExpiryKey(g.expiry)} disabled={g.view.kind === 'aggregate'}
          title={g.view.kind === 'aggregate' ? 'Pick a futures contract to filter option expiries' : undefined}
          onChange={event => g.set('expiry', parseGammaExpiry(event.target.value))}>
          <option value="all">All</option>
          {(g.focusRow?.option_expiries ?? []).map(item => <option
            key={`${item.option_expiry}:${item.trading_class}`}
            value={`${item.option_expiry}:${item.trading_class}`}
          >
            {optionExpiryLabel(item)}
          </option>)}
        </select>
      </label>
      <label className={fieldLabel}>Snapshot
        <select className={select} value={g.snapshotDate ?? ''} onChange={event => g.set('snapshotDate', event.target.value || null)}>
          <option value="">Current</option>
          {snapshotDates.slice(1).map(date => <option key={date} value={date}>{date}</option>)}
        </select>
      </label>
      <div className={fieldLabel}>Comparison
        <div className="flex flex-wrap items-center gap-2">
          <SegmentedControl<GammaCompareChoice> label="Comparison snapshot" value={g.compare} onChange={value => g.set('compare', value)}
            options={(['prior', 'previous', '1w', '1m', 'custom'] as const).map(value => ({ value, label: GAMMA_COMPARE_LABELS[value] }))} />
          {g.compare === 'custom'
            ? <input
              type="date"
              aria-label="Custom comparison date"
              max={today}
              className={select}
              value={g.customDate}
              onChange={event => g.set(
                'customDate',
                event.target.value
              )}
            />
            : null}
        </div>
      </div>
      <div className={fieldLabel}><span className="inline-flex items-center">Scenario (proxy)<SignedHint /></span>
        <SegmentedControl label="Positioning scenario" value={g.scenario} onChange={value => g.set('scenario', value)} options={GAMMA_SCENARIOS} />
      </div>
    </div>
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted">
      {quality?.snapshot ? <span>Snapshot <span className="font-mono text-foreground">{quality.snapshot.trading_date} · {utcMinute(quality.snapshot.captured_at).slice(11)}</span>
        {!quality.snapshot.full_chain ? <span className="text-amber"> · narrowed run</span> : null}
        {quality.freshness ? <span className={quality.freshness.stale ? 'font-semibold text-red-200' : ''}> · {quality.freshness.stale ? 'STALE, ' : ''}{Math.round(quality.freshness.age_hours)} h old</span> : null}</span> : null}
      {g.view.kind === 'aggregate' && focusLabel ? <span title="Strikes of different futures sit on different price axes, so strike-level panels show one contract">Strike panels: <span className="text-foreground">
        {focusLabel}
      </span></span> : null}
      {g.view.kind !== 'aggregate' && focusLabel ? <span>Contract <span className="font-mono text-foreground">{focusLabel}</span></span> : null}
      {g.focusRow?.future_price != null ? <span>F <span className="font-mono text-foreground">{fmtPrice(g.focusRow.future_price)}</span></span> : null}
      {g.compare === 'custom' && !g.customDate ? <span className="text-amber">Pick a custom date</span> : null}
      <span>Scenario: <span className="text-foreground">
        {GAMMA_SCENARIOS.find(item => item.value === g.scenario)?.label}
      </span> <span className="text-muted">(assumption, not observed positioning)</span></span>
      <UpdatingTag loading={g.contractsQuery.loading && g.contracts != null} />
      <span className="sm:ml-auto">
        <CoverageLine
          coverage={g.view.kind === 'aggregate' ? quality?.coverage : g.focusRow?.coverage}
          label={g.view.kind === 'aggregate' ? 'All CL:' : `${g.code(g.focus)}:`}
        />
      </span>
    </div>
    <QualityWarnings quality={quality} />
  </section>
}
