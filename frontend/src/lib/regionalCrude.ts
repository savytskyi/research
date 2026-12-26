import type {
  ChinaSeasonalRow, RegionalCommonRow, RegionalCrude, RegionalEstimated, RegionalLevelClass, RegionalObserved, RegionalRegion, RegionalSeries,
  RegionalStats, SeasonalRow
} from '../../shared/types/inventoryIntel.ts'
import { ordinal } from './inventoryIntel.ts'

// Presentation helpers for the Regional Crude Inventories section on /inventories. Every statistic comes from
// /api/inventory-intel/regional_crude (inventory_intel/regional_crude.py); this only formats it and reshapes it for
// the shared chart engine. Regions are never added together here either.

export type StockKind = 'commercial' | 'strategic'
export type DeviationMode = 'latest' | 'common'

/** Level classes: below norm amber, near norm grey, above norm blue (validated against the dark panel surface). */
export const LEVEL_COLORS: Record<RegionalLevelClass, string> = { below: '#c9792a', near: '#8b98a8', above: '#5b8def', unknown: '#475569' }
export const LEVEL_LABEL: Record<RegionalLevelClass, string> = { below: 'Below norm', near: 'Near norm', above: 'Above norm', unknown: 'Unknown' }
export const UNAVAILABLE = 'unavailable'

const minus = (s: string) => s.replace('-', '−')
export function fmtMb(v: number | null | undefined, signed = false, digits = 1) {
  if (v == null || !Number.isFinite(v)) return '—'
  const s = v.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
  return minus(signed && v > 0 ? `+${s}` : s)
}
export const fmtPct = (v: number | null | undefined) => v == null ? '—' : minus(`${v > 0 ? '+' : ''}${v.toFixed(1)}%`)

export const isObserved = (s: RegionalSeries): s is RegionalObserved => s.available && s.kind === 'observed'
export const isEstimated = (s: RegionalSeries): s is RegionalEstimated => s.available && s.kind === 'estimated'

const periodWord = (frequency: string) => frequency === 'weekly' ? 'w/w' : 'm/m'
export const trendText = (t: RegionalStats['trend'], frequency: string) =>
  t.direction === 'unknown' ? 'unknown' : `${t.direction} (${t.periods} ${frequency === 'weekly' ? 'wk' : 'mo'})`
export const VS_NORMAL: Record<RegionalStats['trend']['vs_normal'], string> = {
  tighter: 'draws more / builds less than normal', looser: 'builds more / draws less than normal', in_line: 'in line with normal', unknown: 'vs normal unknown'
}

export type Cell = { text: string; detail?: string; tone?: 'muted' | 'warn' }
export type TableRow = { id: string; region: string; label: string; kind: 'observed' | 'estimated' | 'unavailable'
  level: Cell; change: Cell; ytd: Cell; deviation: Cell; percentile: Cell; trend: Cell; observed: Cell; source: Cell; quality: Cell
  levelClass: RegionalLevelClass }

const na = (reason?: string | null): Cell => ({ text: UNAVAILABLE, detail: reason ?? undefined, tone: 'muted' })

/** One table row per region for the chosen stock kind. Missing metrics read "unavailable" with the reason; nothing is filled. */
export function tableRow(region: RegionalRegion, kind: StockKind): TableRow {
  const s = region[kind]
  const base = { id: region.id, region: region.label, label: s.label }
  if (isObserved(s)) {
    const L = s.latest
    const f = s.freshness
    return {
      ...base,
      kind: 'observed',
      levelClass: L.level_class,
      level: { text: `${fmtMb(L.value)} mb`, detail: s.basis },
      change: L.change == null ? na(L.change_reason) : {
        text: `${fmtMb(
          L.change,
          true,
          2
        )} mb`,
        detail: `${periodWord(s.frequency)} vs ${L.previous_period?.slice(
          0,
          s.frequency === 'weekly' ? 10 : 7
        )}`
      },
      ytd: L.ytd_change == null ? na(L.ytd_reason) : {
        text: `${fmtMb(
          L.ytd_change,
          true
        )} mb`,
        detail: `since ${L.ytd_base?.slice(
          0,
          s.frequency === 'weekly' ? 10 : 7
        )}`
      },
      deviation: L.deviation == null ? na(L.seasonal_reason) : {
        text: `${fmtMb(
          L.deviation,
          true
        )} mb`,
        detail: `${fmtPct(L.deviation_pct)} vs 5-yr avg ${fmtMb(L.average)}${L.range_position && L.range_position !== 'within' ? ` · ${L.range_position} 5-yr range` : ''}`
      },
      percentile: L.percentile == null ? na(L.percentile_reason) : { text: ordinal(L.percentile), detail: LEVEL_LABEL[L.level_class] },
      trend: { text: trendText(L.trend, s.frequency), detail: L.trend.direction === 'unknown' ? (L.trend.reason ?? undefined) : VS_NORMAL[L.trend.vs_normal] },
      observed: {
        text: L.period_label,
        detail: `${s.frequency} · published ${f.published ?? 'unknown'}${f.lag_days != null ? ` (${f.lag_days} d lag)` : ''}`,
        tone: f.stale ? 'warn' : undefined
      },
      source: { text: s.source, detail: s.scope },
      quality: {
        text: f.stale ? `stale (${f.age_days} d old)` : s.quality.status,
        detail: s.quality.notes.join(' · ') || undefined,
        tone: f.stale || s.quality.status !== 'observed' ? 'warn' : undefined
      }
    }
  }
  if (isEstimated(s)) {
    const L = s.latest
    const f = s.freshness
    return {
      ...base,
      kind: 'estimated',
      levelClass: 'unknown',
      level: na(s.level.reason),
      change: { text: `${fmtMb(L.residual, true, 2)} mb/d`, detail: `implied, ${L.period} (${fmtMb(L.residual_mb, true)} mb)`, tone: 'warn' },
      ytd: L.ytd_mb == null ? na(L.ytd_reason) : {
        text: `${fmtMb(
          L.ytd_mb,
          true,
          0
        )} mb`,
        detail: `implied through ${L.ytd_through}${L.ytd_norm_mb != null ? `; avg ${fmtMb(
          L.ytd_norm_mb,
          true,
          0
        )} mb` : ''}`,
        tone: 'warn'
      },
      deviation: L.deviation == null ? na(L.norm_reason) : {
        text: `${fmtMb(
          L.deviation,
          true,
          2
        )} mb/d`,
        detail: `implied change vs its ${L.norm_years[0]}–${L.norm_years.at(-1)} avg ${fmtMb(
          L.norm,
          true,
          2
        )} mb/d (not a level)`,
        tone: 'warn'
      },
      percentile: na('no observed level'),
      trend: { text: L.direction, detail: 'model residual', tone: 'warn' },
      observed: {
        text: L.period,
        detail: `${s.frequency} · inputs by ${f.published ?? 'unknown'}${f.lag_days != null ? ` (${f.lag_days} d lag)` : ''}`,
        tone: f.stale ? 'warn' : undefined
      },
      source: { text: s.source, detail: s.scope },
      quality: { text: 'estimated', detail: s.quality.notes.join(' · '), tone: 'warn' }
    }
  }
  const r = na(s.reason)
  return { ...base, kind: 'unavailable', levelClass: 'unknown', level: r, change: na(), ytd: na(), deviation: na(), percentile: na(), trend: na(),
    observed: na(), source: na(), quality: { text: UNAVAILABLE, detail: s.reason ?? undefined, tone: 'muted' } }
}

export type DeviationBar = {
  id: string;
  label: string;
  pct: number;
  period: string;
  frequency: string;
  levelClass: RegionalLevelClass;
  percentile: number | null
}
export type DeviationResult = { bars: DeviationBar[]; excluded: { label: string; reason: string }[]; month: string | null }

/** Each region's percent distance from its own same-season five-year average: relative tightness, never summed levels. */
export function deviationBars(data: RegionalCrude, kind: StockKind, mode: DeviationMode): DeviationResult {
  const bars: DeviationBar[] = []
  const excluded: { label: string; reason: string }[] = []
  if (mode === 'common') {
    const common = data.common[kind]
    if (!common) return { bars, excluded: [{ label: 'All regions', reason: 'fewer than two regions have observed levels' }], month: null }
    for (const r of data.regions) {
      const row = common.rows.find((x: RegionalCommonRow) => x.id === r.id)
      if (!row) {
        excluded.push({ label: r.label, reason: reasonFor(r[kind]) })
        continue
      }
      if (!row.available) {
        excluded.push({ label: r.label, reason: row.reason })
        continue
      }
      if (row.deviation_pct == null) {
        excluded.push({ label: r.label, reason: row.seasonal_reason ?? 'no seasonal average' })
        continue
      }
      bars.push({
        id: r.id,
        label: r.label,
        pct: row.deviation_pct,
        period: row.period_label,
        frequency: row.frequency,
        levelClass: row.level_class,
        percentile: row.percentile
      })
    }
    return { bars, excluded, month: common.month }
  }
  for (const r of data.regions) {
    const s = r[kind]
    if (!isObserved(s)) {
      excluded.push({ label: r.label, reason: reasonFor(s) })
      continue
    }
    if (s.latest.deviation_pct == null) {
      excluded.push({ label: r.label, reason: s.latest.seasonal_reason ?? 'no seasonal average' })
      continue
    }
    bars.push({
      id: r.id,
      label: r.label,
      pct: s.latest.deviation_pct,
      period: s.latest.period_label,
      frequency: s.frequency,
      levelClass: s.latest.level_class,
      percentile: s.latest.percentile
    })
  }
  return { bars, excluded, month: null }
}

function reasonFor(s: RegionalSeries) {
  if (isEstimated(s)) return 'no observed stock level (implied balance only)'
  return s.available ? 'not comparable' : s.reason ?? UNAVAILABLE
}

export type MiniRow = { label: string; current: number | null; previous: number | null; average: number | null; range: [number, number] | null }

/** Rows for a small seasonal chart: current year, previous year, five-year average and min–max (null without full history). */
export function miniRows(rows: (SeasonalRow | ChinaSeasonalRow)[]): MiniRow[] {
  return rows.map(r => ({ label: r.label, current: r.current, previous: r.previous_year, average: r.mean ?? null,
    range: r.min != null && r.max != null ? [r.min, r.max] : null }))
}

/** Latest observation dates of all regions, for the header line (stale ones flagged). */
export function observationLine(data: RegionalCrude, kind: StockKind) {
  return data.regions.map(r => {
    const s = r[kind]
    if (isObserved(s) || isEstimated(s)) return {
      label: r.label,
      period: isObserved(s) ? s.latest.period_label : s.latest.period,
      stale: s.freshness.stale,
      estimated: isEstimated(s)
    }
    return { label: r.label, period: null, stale: false, estimated: false }
  })
}
