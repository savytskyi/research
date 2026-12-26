import { SegmentedControl } from '../Controls'
import { isUnavailable } from '../../hooks/useOptions'
import { COMPARE_LABELS, COMPARE_PRESETS, expiryKey, freshnessNotices, expiryLabel, futureLabel, snapshotLabel, STRIKE_WINDOWS, type CompareChoice } from '../../lib/optionsFlow'
import { useOptionsFlow, useOverview } from './OptionsFlowContext'
import { CompletenessBadge, ResolvedChip, UpdatingTag } from './OptionsShared'

const select = 'w-full min-w-0 max-w-full truncate rounded border border-edge bg-ink px-2 py-1.5 text-xs text-foreground sm:w-auto'
const fieldLabel = 'flex min-w-0 max-w-full flex-col gap-1 text-[10px] font-semibold uppercase tracking-[0.14em] text-muted'

/** Shared Options Flow filters plus the snapshots they actually resolved to. */
export function OptionsFlowFilters() {
  const { filters, setFilter, futures, expiries, snapshots, future, expiry } = useOptionsFlow()
  const overview = useOverview()
  const data = overview.data && !isUnavailable(overview.data) ? overview.data : null
  const current = data?.snapshots.current
  const comparison = data?.snapshots.comparison
  const today = new Date().toISOString().slice(0, 10)
  const notices = freshnessNotices(data?.freshness, comparison, COMPARE_LABELS[filters.compare])

  return <section
    className="z-20 lg:sticky lg:top-[104px] space-y-2 rounded-xl border border-edge bg-panel/95 p-3 backdrop-blur"
    aria-label="Options Flow filters"
  >
    <div className="grid gap-3 sm:flex sm:flex-wrap sm:items-end">
      <label className={fieldLabel}>Future
        <select className={select} value={future?.local_symbol ?? ''} onChange={event => setFilter('future', event.target.value)}>
          {futures.map(item => <option key={item.con_id} value={item.local_symbol} disabled={item.position == null && item.expiries_with_data === 0}>
            {futureLabel(item)}{item.expiries_with_data ? '' : ' · no data'}
          </option>)}
        </select>
      </label>
      <label className={fieldLabel}>Option expiry
        <select className={select} value={expiry ? expiryKey(expiry) : ''} onChange={event => setFilter('expiry', event.target.value)}>
          {expiries.filter(item => !item.expired || item.snapshots > 0).map(item => <option key={expiryKey(item)} value={expiryKey(item)}>{expiryLabel(item)}{item.expired ? ' · expired' : ''}</option>)}
        </select>
      </label>
      <label className={fieldLabel}>Current snapshot
        <select className={select} value={filters.asOf ?? ''} onChange={event => setFilter('asOf', event.target.value || null)}>
          <option value="">Latest stored capture</option>
          {filters.asOf && !snapshots.some(item => item.captured_at === filters.asOf) && <option value={filters.asOf}>{filters.asOf}</option>}
          {snapshots.map(item => <option key={item.run_id} value={item.captured_at}>{snapshotLabel(item)}</option>)}
        </select>
      </label>
      <div className={fieldLabel}>Compare with
        <div className="flex flex-wrap items-center gap-2">
          <SegmentedControl<CompareChoice> label="Comparison snapshot" value={filters.compare} onChange={value => setFilter('compare', value)}
            options={([...COMPARE_PRESETS, 'custom'] as const).map(value => ({ value, label: COMPARE_LABELS[value] }))} />
          {filters.compare === 'custom'
            ? <input
              type="date"
              aria-label="Custom comparison date"
              max={today}
              className={select}
              value={filters.customDate}
              onChange={event => setFilter(
                'customDate',
                event.target.value
              )}
            />
            : null}
        </div>
      </div>
      <div className={fieldLabel}>Strikes around F
        <SegmentedControl
          label="Strike range"
          value={filters.window}
          onChange={value => setFilter(
            'window',
            value
          )}
          options={STRIKE_WINDOWS.map(item => ({ ...item }))}
        />
      </div>
    </div>
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      <ResolvedChip label="Current" resolution={current} />
      <ResolvedChip
        label={`vs ${COMPARE_LABELS[filters.compare]}${filters.compare === 'custom' && !filters.customDate ? ' (pick a date; using Previous)' : ''}`}
        resolution={comparison}
      />
      {current?.snapshot?.future_price != null ? <span className="text-[11px] text-muted">F <span className="font-mono text-foreground">
        {current.snapshot.future_price.toFixed(2)}
      </span></span> : null}
      {data?.dte != null ? <span className="text-[11px] text-muted">{data.dte} DTE</span> : null}
      <UpdatingTag loading={overview.loading && data != null} />
      <div className="sm:ml-auto"><CompletenessBadge snapshot={current?.snapshot} /></div>
    </div>
    {notices.length ? <ul className="space-y-0.5 text-[11px]" aria-label="Data freshness">
      {notices.map(notice => <li
        key={notice.text}
        className={notice.tone === 'warning' ? 'text-amber' : 'text-muted'}
      >
        {notice.tone === 'warning' ? '⚠ ' : ''}
        {notice.text}
      </li>)}
    </ul> : null}
  </section>
}
