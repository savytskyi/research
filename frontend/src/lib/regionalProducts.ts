import type { RegionalComparisonCell, RegionalProductPanel, RegionalProductRegion, RegionalSummaryBasket, RegionalSummaryMember, RegionalWeeklySummary } from '../../shared/types/inventoryIntel.ts'
import { ordinal } from './inventoryIntel.ts'

// Presentation helpers for the regional weekly product inventories panel (US, China survey; ARA / Singapore / Fujairah /
// Japan are licence-restricted gaps). Every statistic comes
// from /api/inventory-intel/regional_products (inventory_intel/regional_products.py); this only formats it.

const sign = (x: number) => x < 0 ? '−' : x > 0 ? '+' : ''

/** A level or change in the panel's own unit: thousand barrels read as million barrels, thousand tonnes stay kt.
 * Never converted between barrels and tonnes. */
export function formatLevel(value: number | null | undefined, unit: 'kb' | 'kt', signed = false): string {
  if (value == null || !Number.isFinite(value)) return '—'
  const prefix = signed ? sign(value) : value < 0 ? '−' : ''
  if (unit === 'kb') return `${prefix}${(Math.abs(value) / 1000).toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })} mb`
  return `${prefix}${Math.abs(value).toLocaleString('en-US', { maximumFractionDigits: 0 })} kt`
}

/** Display unit for axes and captions. */
export const displayUnit = (unit: 'kb' | 'kt') => unit === 'kb' ? 'million barrels' : 'thousand metric tonnes'

export type Compatibility = { levels: boolean; seasonalPosition: boolean; reasons: string[] }
type Comparable = { category: string; frequency: string; unit: string }

/** Mirror of regional_products.compatibility: levels side by side only for the same category, frequency and unit;
 * seasonal position (percentile, distance from the range) for the same category and frequency. */
export function compatibility(a: Comparable, b: Comparable): Compatibility {
  const reasons: string[] = []
  if (a.category !== b.category) reasons.push(`different categories (${a.category} vs ${b.category})`)
  if (a.frequency !== b.frequency) reasons.push(`different frequencies (${a.frequency} vs ${b.frequency})`)
  const seasonalPosition = reasons.length === 0
  if (a.unit !== b.unit) reasons.push(`different units (${a.unit} vs ${b.unit}); no conversion is applied`)
  return { levels: reasons.length === 0, seasonalPosition, reasons }
}

/** Plain words for where the latest week sits against the five-year range of the aligned week. */
export function positionText(panel: RegionalProductPanel): string {
  const s = panel.seasonal
  if (!s || s.range_position == null) return 'no five-year range'
  if (s.range_position === 'below') return `below the 5-yr low by ${formatLevel(-(s.distance_to_low ?? 0), panel.unit)}`
  if (s.range_position === 'above') return `above the 5-yr high by ${formatLevel(s.distance_to_high, panel.unit)}`
  return `inside the 5-yr range (${Math.round(s.range_position_pct ?? 0)}% of the way from low to high)`
}

export type Tone = 'low' | 'high' | 'neutral'
/** Below / above the range drives the row's colour; inside the range is neutral. */
export const positionTone = (panel: RegionalProductPanel): Tone =>
  panel.seasonal?.range_position === 'below' ? 'low' : panel.seasonal?.range_position === 'above' ? 'high' : 'neutral'

export type TableRow = {
  id: string; category: string; title: string; seriesId: string; period: string | null; tone: Tone
  cells: Array<{ key: string; value: string; title?: string }>
  sameWeek: Array<{ year: number; value: string; title: string }>
}

/** Column heads of the category table (labels depend on the reference window, e.g. 2021–2025). */
export function tableHead(reference: string) {
  return ['Level', 'w/w', `${reference} low`, `${reference} high`, 'vs low', 'vs high', 'Position', `Pct ${reference}`, 'Pct all yrs']
}

/** One row per available panel; unavailable panels keep their reason in a single cell. */
export function tableRows(panels: RegionalProductPanel[]): TableRow[] {
  return panels.map(p => {
    const l = p.latest, s = p.seasonal
    const fmt = (v: number | null | undefined, signed = false) => formatLevel(v, p.unit, signed)
    if (!p.available || !l || !s) {
      return { id: p.id, category: p.category_label, title: p.title, seriesId: p.series_id, period: null, tone: 'neutral' as Tone,
        cells: [{ key: 'reason', value: `Unavailable: ${p.reason ?? 'no data'}` }], sameWeek: [] }
    }
    return {
      id: p.id, category: p.category_label, title: p.title, seriesId: p.series_id, period: l.period, tone: positionTone(p),
      cells: [
        { key: 'level', value: fmt(l.value), title: `week ending ${l.period}` },
        {
          key: 'change',
          value: l.change == null ? '—' : fmt(
            l.change,
            true
          ),
          title: l.change == null ? 'No observation for the exact prior week' : `vs ${l.previous_period}`
        },
        { key: 'low', value: fmt(s.range_low) },
        { key: 'high', value: fmt(s.range_high) },
        { key: 'to_low', value: fmt(s.distance_to_low, true), title: 'Latest minus the five-year low of the aligned week' },
        { key: 'to_high', value: fmt(s.distance_to_high, true), title: 'Latest minus the five-year high of the aligned week' },
        {
          key: 'position',
          value: s.range_position == null ? '—' : s.range_position === 'within' ? `${Math.round(s.range_position_pct ?? 0)}%` : s.range_position,
          title: positionText(p)
        },
        {
          key: 'pct',
          value: l.percentile == null ? '—' : ordinal(l.percentile),
          title: l.percentile == null ? (l.percentile_reason ?? '') : (l.percentile_basis ?? '')
        },
        { key: 'pct_all', value: s.all_years_percentile == null ? '—' : ordinal(s.all_years_percentile),
          title: `aligned week in ${s.all_years_n} prior years since ${s.all_years_first ?? '—'}` }
      ],
      sameWeek: s.same_week.map(w => ({
        year: w.year, value: w.value == null ? '—' : fmt(w.value),
        title: w.value == null ? `no ${w.year} week ending aligned with ${l.period}`
          : `${w.period}: ${fmt(w.value)}; w/w that year ${w.change == null ? '—' : fmt(w.change, true)}; latest minus ${w.year}: ${fmt(w.difference, true)}`
      }))
    }
  })
}

/** Default categories drawn side by side: every available panel. */
export const defaultSelection = (region: RegionalProductRegion) => region.panels.filter(p => p.available).map(p => p.id)

/** Toggle one panel id, keeping config order; the last selected panel cannot be removed. */
export function toggleSelection(region: RegionalProductRegion, selected: string[], id: string): string[] {
  const next = selected.includes(id) ? selected.filter(x => x !== id) : [...selected, id]
  if (!next.length) return selected
  return region.panels.map(p => p.id).filter(x => next.includes(x))
}

/** Comparison matrix cell text. */
export function cellText(cell: RegionalComparisonCell, panel?: RegionalProductPanel): { value: string; title: string; tone: Tone | 'muted' } {
  if (cell.status === 'available' && panel?.available && panel.latest) {
    const pct = panel.latest.percentile
    if (pct == null && panel.seasonal?.range_position == null) {
      return { value: 'no 5-yr range', title: panel.latest.percentile_reason ?? 'Fewer than five prior years of the aligned week', tone: 'muted' }
    }
    return { value: `${pct == null ? '—' : ordinal(pct)} · ${panel.seasonal?.range_position ?? '—'}`, title: positionText(panel), tone: positionTone(panel) }
  }
  if (cell.status === 'available' || cell.status === 'unavailable') return { value: 'unavailable', title: panel?.reason ?? '', tone: 'muted' }
  if (cell.status === 'not_collected') return { value: 'not collected', title: 'Published by the official source but not collected (licence)', tone: 'muted' }
  if (cell.status === 'not_comparable') return { value: 'not comparable', title: cell.reason ?? '', tone: 'muted' }
  return { value: 'not reported', title: 'The source does not publish this category', tone: 'muted' }
}

const signedPct = (p: number | null | undefined, digits = 1) => p == null || !Number.isFinite(p) ? '—'
  : `${sign(p)}${Math.abs(p).toFixed(digits)}%`

export type SummaryMemberLine = {
  region: string; name: string; period: string; weekBasis: string; level: string; change: string; changePct: string
  /** Signed share of the half-width bar (−1 … 1), scaled to the largest |w/w %| in the summary. */
  bar: number | null; direction: 'build' | 'draw' | 'flat' | 'unknown'
  yearChange: string; position: string; positionTitle: string; stale: boolean; warnings: string[]
}
export type SummaryLine = { category: string; label: string; members: SummaryMemberLine[]; missing: string; basket: string; basketAvailable: boolean }

/** Seasonal position in words for a summary member: percentile and range, or why there is none. */
export function memberPosition(m: RegionalSummaryMember): { value: string; title: string } {
  if (m.percentile == null) return { value: 'no 5-yr range', title: m.percentile_reason ?? 'Fewer than five prior years of the aligned week' }
  const where = m.range_position === 'within' ? `${Math.round(m.range_position_pct ?? 0)}% of range` : m.range_position ?? '—'
  return {
    value: `${ordinal(m.percentile)} · ${where}`,
    title: 'Seasonal percentile (aligned week ± 2 weeks, five prior years) · position vs the five-year range'
  }
}

export function basketText(b: RegionalSummaryBasket): string {
  if (b.available) return `${b.label}: ${formatLevel(b.change, b.unit, true)} w/w to ${formatLevel(b.level, b.unit)} (${b.regions.join(' + ')})`
  return `No basket total: ${b.reasons.join('; ')}`
}

/** Rows of the cross-region weekly change summary. Every value stays in its region's own unit and reporting week;
 * only the bar uses the unit-free w/w % so barrels and tonnes can share an axis without conversion. */
export function summaryLines(summary: RegionalWeeklySummary): SummaryLine[] {
  const pcts = summary.rows.flatMap(r => r.members.map(m => Math.abs(m.change_pct ?? 0)))
  const scale = Math.max(1, ...pcts)
  return summary.rows.map(r => ({
    category: r.category, label: r.label,
    members: r.members.map(m => {
      const pos = memberPosition(m)
      return {
        region: m.region, name: m.name, period: m.period, weekBasis: m.week_basis ?? '',
        level: formatLevel(m.level, m.unit), change: formatLevel(m.change, m.unit, true), changePct: signedPct(m.change_pct, 2),
        bar: m.change_pct == null ? null : Math.max(-1, Math.min(1, m.change_pct / scale)),
        direction: m.change == null ? 'unknown' : m.change > 0 ? 'build' : m.change < 0 ? 'draw' : 'flat',
        yearChange: m.year_change == null ? '—' : `${formatLevel(m.year_change, m.unit, true)} (${signedPct(m.year_change_pct)})`,
        position: pos.value, positionTitle: pos.title, stale: m.stale === true, warnings: m.warnings
      }
    }),
    missing: r.missing.map(x => x.name).join(', '),
    basket: basketText(r.basket), basketAvailable: r.basket.available
  }))
}
