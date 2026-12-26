import type { ChangeItem } from '../../shared/types/whatChanged'

// Presentation helpers for the What Changed feed rows (pages/OverviewPage.tsx). They only format fields the server
// already sends (server/whatChanged.ts); nothing here ranks, filters, classifies or reorders items.

const LEADING_NUMBER = /^[+\-−]?(?:\d[\d,]*)?\.?\d+/

/**
 * The server's change label with the item's unit when the label leaves it out: "−0.88" + "USD/bbl" reads "−0.88 USD/bbl",
 * "+5.00 (5.6% of F)" + "strike" reads "+5.00 strike (5.6% of F)". Labels that already carry a unit, a percentage or a
 * σ (e.g. "−13.3% · −1.8σ vs 1Y") and text labels ("New high-severity warning", "neutral → bullish") stay as sent.
 */
export function changeWithUnit(changeLabel: string, unit: string): string {
  const match = LEADING_NUMBER.exec(changeLabel)
  const trimmedUnit = unit.trim()
  if (!match || !trimmedUnit) return changeLabel
  const rest = changeLabel.slice(match[0].length)
  const next = rest.trimStart()
  if (next.startsWith('%') || next.startsWith('σ') || next.startsWith(trimmedUnit)) return changeLabel
  return `${match[0]} ${trimmedUnit}${rest}`
}

export type ChangeDetail = { label: string; value: string }

/** Every field the previous feed row showed, labelled for the expanded view, in reading order. */
export function changeDetails(item: ChangeItem, timeLabel: (value: string | null) => string): ChangeDetail[] {
  const [primary, ...context] = item.basis
  // A level percentile never ranks an item; the old row did not show it as the primary reason either.
  const levelOnly = primary?.kind === 'level_percentile'
  const details: ChangeDetail[] = [
    { label: 'Change', value: item.changeLabel },
    { label: 'Comparison', value: `${item.previousLabel} → ${item.currentLabel}` },
    {
      label: 'Observation dates',
      value: `${item.previousDate ? timeLabel(item.previousDate) : '—'} → ${item.currentDate ? timeLabel(item.currentDate) : '—'}`
    },
    { label: 'Became known', value: timeLabel(item.timestamp ?? item.currentDate) },
    { label: 'Source', value: item.source }
  ]
  if (primary && !levelOnly) details.push({ label: 'Why it ranks', value: primary.label })
  const contextLabels = (levelOnly ? item.basis : context).map(basis => basis.label)
  if (contextLabels.length) details.push({ label: 'Context', value: contextLabels.join(' · ') })
  if (item.stale) details.push({ label: 'Stale', value: item.staleReason ?? 'Stale observation' })
  return details
}
