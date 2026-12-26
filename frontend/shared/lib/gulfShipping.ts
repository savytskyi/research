// Hormuz & Gulf oil flows. Shared arithmetic for /api/hormuz/shipping, the
// Hormuz & Gulf Oil Flows page and the compact Market Pulse summary. Normalizes existing IMF PortWatch series
// (chokepoint transits; port calls and AIS-modelled tanker loading/import tonnes) to pre-disruption baselines.
// Baseline windows come from PortWatch's own curated disruption events (HORMUZ-26, RED SEA TENSIONS), not from
// hand-typed dates. Nothing here is converted to barrels or presented as exports: port tonnes are PortWatch's
// modelled payload change from AIS draught, a relative activity index only.

export const DAY = 86_400_000
const iso = (ms: number) => new Date(ms).toISOString().slice(0, 10)
export const addDays = (date: string, days: number) => iso(Date.parse(`${date}T00:00:00Z`) + days * DAY)

export type ChokepointMetric = 'tanker' | 'all' | 'capacity'
export type PortMetric = 'calls' | 'loading' | 'inbound' | 'all_calls'
export type ShippingMetric = ChokepointMetric | PortMetric

/** PortWatch field behind each metric. */
export const CHOKEPOINT_FIELDS: Record<ChokepointMetric, string> = { tanker: 'n_tanker', all: 'n_total', capacity: 'capacity_tanker' }
export const PORT_FIELDS: Record<PortMetric, string> = { calls: 'portcalls_tanker', loading: 'export_tanker', inbound: 'import_tanker', all_calls: 'portcalls' }

export const METRIC_LABEL: Record<ShippingMetric, string> = {
  tanker: 'AIS-visible tanker transits (both directions)', all: 'All-vessel transits', capacity: 'Tanker transit capacity (modelled t)',
  calls: 'Tanker port calls', loading: 'Est. tanker cargo loaded (PortWatch modelled t)', inbound: 'Inbound tanker activity (modelled import t)',
  all_calls: 'All-vessel port calls'
}
/** Metrics measured in PortWatch modelled tonnes (not counts). */
export const isTonnes = (metric: ShippingMetric) => metric === 'loading' || metric === 'inbound' || metric === 'capacity'

/** One calendar day; values are daily PortWatch numbers, null when not observed (never zero-filled). */
export type DailyRow = { date: string; observed: boolean; provisional: boolean; values: Record<string, number | null> }

/** Ensures one row per calendar day between the first and last row; inserted days are unobserved. */
export function calendar(rows: DailyRow[]): DailyRow[] {
  if (!rows.length) return []
  const byDate = new Map(rows.map(r => [r.date, r]))
  const sorted = [...byDate.keys()].sort()
  const out: DailyRow[] = []
  for (let d = sorted[0]; d <= sorted.at(-1)!; d = addDays(d, 1)) out.push(byDate.get(d) ?? { date: d, observed: false, provisional: false, values: {} })
  return out
}

/**
 * Strict sum across member ports, as PortWatch groups are built: a day is blank whenever any
 * member that has started reporting lacks it, so a missing terminal can never look like a fall in activity.
 */
export function strictSum(members: DailyRow[][], fields: string[]): Array<DailyRow & { reporting: number; expected: number }> {
  const series = members.map(calendar).filter(m => m.length)
  if (!series.length) return []
  const starts = series.map(m => m.find(r => r.observed)?.date ?? '9999-12-31')
  const maps = series.map(m => new Map(m.map(r => [r.date, r])))
  const first = [...starts].sort()[0]
  const last = series.map(m => m.at(-1)!.date).sort().at(-1)!
  const out: Array<DailyRow & { reporting: number; expected: number }> = []
  for (let d = first; d <= last; d = addDays(d, 1)) {
    const active = maps.filter((_, i) => starts[i] <= d)
    const rows = active.map(m => m.get(d)).filter((r): r is DailyRow => !!r && r.observed)
    const complete = rows.length === active.length && active.length > 0
    const values: Record<string, number | null> = {}
    for (const f of fields) {
      const nums = rows.map(r => r.values[f])
      values[f] = complete && nums.every(v => typeof v === 'number') ? (nums as number[]).reduce((a, b) => a + b, 0) : null
    }
    out.push({ date: d, observed: complete, provisional: rows.some(r => r.provisional), values, reporting: rows.length, expected: active.length })
  }
  return out
}

/** Trailing 7-calendar-day mean; null unless all 7 days are observed with a value (same rule as PortWatch `_7d`). */
export const rolling7 = (rows: DailyRow[], field: string) => rollingMean(rows, field, 7)

/** Trailing n-calendar-day mean; null unless all n days are observed with a value. */
export function rollingMean(rows: DailyRow[], field: string, n: number): Array<number | null> {
  return rows.map((_, i) => {
    if (i < n - 1) return null
    let sum = 0
    for (let j = i - n + 1; j <= i; j++) {
      const v = rows[j].observed ? rows[j].values[field] : null
      if (typeof v !== 'number') return null
      sum += v
    }
    return sum / n
  })
}

export type BaselineId = 'pre_hormuz' | 'pre_red_sea'
export type BaselineWindow = { id: BaselineId; label: string; event: string; eventStart: string; from: string; to: string }
export type DisruptionEvent = { event_type: string; event_name: string; title?: string; from_at: string; monitored_chokepoints: string }

/**
 * The 365 days before PortWatch's own curated (type OT) disruption for Hormuz (chokepoint6) and for Bab el-Mandeb
 * (chokepoint4, "RED SEA TENSIONS"). The Red Sea window matters because Bab el-Mandeb and Suez were already depressed
 * in the year before HORMUZ-26, so "% of pre-Hormuz normal" understates their loss vs 2023.
 */
export function baselineWindows(events: DisruptionEvent[]): BaselineWindow[] {
  const pick = (chokepoint: string) => events
    .filter(e => e.event_type === 'OT' && e.from_at && String(e.monitored_chokepoints ?? '').split(/[;, ]+/).includes(chokepoint))
    .sort((a, b) => a.from_at.localeCompare(b.from_at)).at(-1)
  const out: BaselineWindow[] = []
  const hormuz = pick('chokepoint6'), redSea = pick('chokepoint4')
  for (const [id, e, label] of [['pre_hormuz', hormuz, 'Pre-Hormuz year'], ['pre_red_sea', redSea, 'Pre-Red Sea year']] as const) {
    if (!e) continue
    const start = e.from_at.slice(0, 10)
    out.push({ id, label, event: e.event_name || e.title || '', eventStart: start, from: addDays(start, -365), to: addDays(start, -1) })
  }
  return out
}

export type Baseline = { mean: number; days: number; expected: number }
/** Mean of observed daily values in the window; null below 90% coverage, so a gappy year cannot define "normal". */
export function baselineMean(rows: DailyRow[], field: string, from: string, to: string, minShare = 0.9): Baseline | null {
  const expected = Math.round((Date.parse(to) - Date.parse(from)) / DAY) + 1
  const values = rows.filter(r => r.date >= from && r.date <= to && r.observed).map(r => r.values[field]).filter((v): v is number => typeof v === 'number')
  if (expected <= 0 || values.length < expected * minShare) return null
  return { mean: values.reduce((a, b) => a + b, 0) / values.length, days: values.length, expected }
}

/** Compact chart/API row: daily value and strict 7-day mean per metric. */
export type ShippingPoint = { date: string; provisional: boolean } & Record<string, number | null | boolean | string | undefined>

export type Coverage = {
  /** Calendar days in the last 30 (to the dataset's last date) with no complete observation. */
  missing30: number
  /**
   * Ports only: the 28-day all-vessel call rate has stayed under 15% of normal for 14+ days; the date is the day after
   * the last normal-sized day before that.
   * Every vessel class vanishing at once is either a closure or an AIS coverage gap; PortWatch alone cannot tell which.
   */
  silentSince: string | null
}

export type ShippingEntity = {
  id: string; label: string; kind: 'chokepoint' | 'ports'; note: string
  members: Array<{ id: string; name: string }>
  metrics: ShippingMetric[]
  /** baselines[baselineId][metric] */
  baselines: Partial<Record<BaselineId, Partial<Record<ShippingMetric, Baseline | null>>>>
  lastDate: string
  coverage: Coverage
  points: ShippingPoint[]
}

/** Counts keep 3 decimals (a 7-day mean of 1 vessel is 0.143); tonnes are modelled, so whole tonnes are plenty. */
const round = (v: number | null, metric: ShippingMetric) => v == null ? null : isTonnes(metric) ? Math.round(v) : Math.round(v * 1000) / 1000
/** Daily values are only read for the latest-day column; older points carry the 7-day means the charts use. */
export const DAILY_TAIL_DAYS = 35
/** A port is "silent" when its 28-day all-vessel call rate is under 15% of normal for at least 14 days. */
export const SILENT_WINDOW = 28
export const SILENT_SHARE = 0.15
export const SILENT_MIN_DAYS = 14

function silentSince(cal: DailyRow[], field: string, baseline: Baseline | null | undefined): string | null {
  if (!baseline || baseline.mean < 1) return null
  const rate = rollingMean(cal, field, SILENT_WINDOW)
  // Earliest end of a silent 28-day window in the current run (blank windows neither break nor extend it).
  let first = -1
  for (let i = cal.length - 1; i >= 0; i--) {
    const v = rate[i]
    if (v == null) continue
    if (v >= baseline.mean * SILENT_SHARE) break
    first = i
  }
  let lastObserved = cal.length - 1
  while (lastObserved >= 0 && !cal[lastObserved].observed) lastObserved--
  if (first < 0 || lastObserved - first + 1 < SILENT_MIN_DAYS) return null
  // The silence starts the day after the last normal-sized day inside that first window.
  for (let j = first; j > first - SILENT_WINDOW; j--) {
    const v = cal[j].values[field]
    if (typeof v === 'number' && v >= baseline.mean) return cal[j + 1].date
  }
  return cal[first - SILENT_WINDOW + 1].date
}

/** Builds an entity from its daily rows: strict 7-day means, baselines per window, coverage, points from `since`. */
export function buildEntity(meta: Omit<ShippingEntity, 'baselines' | 'lastDate' | 'points' | 'metrics' | 'coverage'>, rows: DailyRow[],
  fields: Partial<Record<ShippingMetric, string>>, windows: BaselineWindow[], since: string, datasetLastDate = ''): ShippingEntity {
  const cal = calendar(rows)
  const metrics = Object.keys(fields) as ShippingMetric[]
  const means = Object.fromEntries(metrics.map(m => [m, rolling7(cal, fields[m]!)])) as Record<ShippingMetric, Array<number | null>>
  const baselines: ShippingEntity['baselines'] = {}
  for (const w of windows) baselines[w.id] = Object.fromEntries(metrics.map(m => [m, baselineMean(cal, fields[m]!, w.from, w.to)]))
  const lastDate = [...cal].reverse().find(r => r.observed)?.date ?? ''
  // Missing days are counted against the dataset's last date, so a member that stopped publishing shows as missing.
  const end = datasetLastDate || lastDate
  const observedDates = new Set(cal.filter(r => r.observed).map(r => r.date))
  let missing30 = 0
  if (end) for (let d = addDays(end, -29); d <= end; d = addDays(d, 1)) if (!observedDates.has(d)) missing30++
  const pre = baselines.pre_hormuz?.all_calls ?? baselines.pre_red_sea?.all_calls
  const coverage: Coverage = { missing30, silentSince: metrics.includes('all_calls') ? silentSince(cal, fields.all_calls!, pre) : null }
  const tail = lastDate ? addDays(lastDate, -DAILY_TAIL_DAYS) : ''
  const points: ShippingPoint[] = []
  cal.forEach((r, i) => {
    if (r.date < since) return
    const p: ShippingPoint = { date: r.date, provisional: r.provisional }
    for (const m of metrics) {
      if (r.date > tail) p[m] = r.observed ? round(r.values[fields[m]!] ?? null, m) : null
      p[`${m}_7d`] = round(means[m][i], m)
    }
    points.push(p)
  })
  return { ...meta, metrics, baselines, lastDate, coverage, points }
}

/** Mean daily value per calendar month; null for any month with an unobserved day (strict, never zero-filled). */
export function monthlyMeans(rows: DailyRow[], field: string): Map<string, number | null> {
  const acc = new Map<string, { sum: number; n: number; days: number; gap: boolean }>()
  for (const r of calendar(rows)) {
    const k = r.date.slice(0, 7)
    const a = acc.get(k) ?? { sum: 0, n: 0, days: new Date(Date.UTC(+k.slice(0, 4), +k.slice(5, 7), 0)).getUTCDate(), gap: false }
    const v = r.observed ? r.values[field] : null
    if (typeof v === 'number') {
      a.sum += v
      a.n++
    } else a.gap = true
    acc.set(k, a)
  }
  return new Map([...acc].map(([k, a]) => [k, !a.gap && a.n === a.days ? a.sum / a.n : null]))
}

// ---------------------------------------------------------------------------------------------------------------
// Client-side readings

export const pctOfNormal = (value: number | null | undefined, baseline: Baseline | null | undefined) =>
  value == null || !baseline || baseline.mean <= 0 ? null : value / baseline.mean * 100

const num = (v: unknown) => typeof v === 'number' ? v : null

export type EntityReading = {
  /** Latest day with a complete 7-day mean (can trail lastDate when a recent day is missing). */
  date: string; provisional: boolean
  daily: number | null; mean7: number | null; baseline: Baseline | null; pct: number | null
  /** 7-day mean minus normal, in the metric's unit (calls/day or modelled t/day). */
  incremental: number | null
  /** Same 7-day mean exactly 7 days earlier, and the change from it. */
  prior7: number | null; change: number | null; changePct: number | null; pctChangePp: number | null
  /** Baseline below 1 per day (or 1,000 t/day): % of normal swings on single vessels. */
  thin: boolean
}

export function reading(e: ShippingEntity, metric: ShippingMetric, baselineId: BaselineId): EntityReading | null {
  const key = `${metric}_7d`
  const latest = [...e.points].reverse().find(p => num(p[key]) != null)
  if (!latest) return null
  const priorDate = addDays(latest.date, -7)
  const prior = e.points.find(p => p.date === priorDate)
  const baseline = e.baselines[baselineId]?.[metric] ?? null
  const mean7 = num(latest[key]), prior7 = prior ? num(prior[key]) : null
  const pct = pctOfNormal(mean7, baseline), priorPct = pctOfNormal(prior7, baseline)
  return {
    date: latest.date, provisional: latest.provisional, daily: num(latest[metric]), mean7, baseline, pct,
    incremental: mean7 != null && baseline ? mean7 - baseline.mean : null,
    prior7, change: mean7 != null && prior7 != null ? mean7 - prior7 : null,
    changePct: mean7 != null && prior7 != null && prior7 > 0 ? (mean7 / prior7 - 1) * 100 : null,
    pctChangePp: pct != null && priorPct != null ? pct - priorPct : null,
    thin: !!baseline && baseline.mean < (isTonnes(metric) ? 1000 : 1)
  }
}

/** Wide chart rows: one column per entity id with its 7-day mean as % of the chosen baseline. */
export function normalizedRows(entities: ShippingEntity[], metric: ShippingMetric, baselineId: BaselineId, from: string) {
  return wideRows(entities, metric, baselineId, from, (v, b) => pctOfNormal(v, b))
}

/** Wide chart rows: 7-day mean minus the baseline mean (calls/day or modelled t/day above or below normal). */
export function incrementalRows(entities: ShippingEntity[], metric: ShippingMetric, baselineId: BaselineId, from: string) {
  return wideRows(entities, metric, baselineId, from, (v, b) => v == null || !b ? null : v - b.mean)
}

function wideRows(entities: ShippingEntity[], metric: ShippingMetric, baselineId: BaselineId, from: string,
  transform: (value: number | null, baseline: Baseline | null) => number | null) {
  const byDate = new Map<string, Record<string, number | string | boolean | null>>()
  for (const e of entities) {
    if (!e.metrics.includes(metric)) continue
    const baseline = e.baselines[baselineId]?.[metric] ?? null
    for (const p of e.points) {
      if (p.date < from) continue
      const row = byDate.get(p.date) ?? { date: p.date, provisional: false }
      row[e.id] = transform(num(p[`${metric}_7d`]), baseline)
      if (p.provisional) row.provisional = true
      byDate.set(p.date, row)
    }
  }
  return [...byDate.values()].sort((a, b) => String(a.date).localeCompare(String(b.date)))
}

// ---------------------------------------------------------------------------------------------------------------
// Entity selection (server): rules over the PortWatch configuration's analyst classifications

export const CHOKEPOINTS = [
  { id: 'chokepoint6', label: 'Strait of Hormuz' },
  { id: 'chokepoint4', label: 'Bab el-Mandeb' },
  { id: 'chokepoint1', label: 'Suez Canal' }
] as const

export type PortMeta = { entity_id: string; entity_name: string; iso3: string; role: string; region_id: string }
export const COUNTRY = { SAU: 'Saudi Arabia', IRQ: 'Iraq', KWT: 'Kuwait', ARE: 'UAE', IRN: 'Iran', QAT: 'Qatar', OMN: 'Oman' } as Record<string, string>

export type PortGroup = { id: string; label: string; note: string; members: PortMeta[] }

/** Group ids used across the page, the summary and the cross-check. */
export const GROUP = {
  gulf: 'gulf_export',
  yanbu: 'saudi_red_sea',
  fujairah: 'uae_fujairah',
  combined: 'gulf_plus_yanbu',
  saudiGulf: 'gulf_export:SAU'
} as const

/**
 * Port groups, one definition for every chart and table:
 * - Persian Gulf crude export terminals: config `role=crude_export`, `region=persian_gulf` (identical to PortWatch
 *   group custom:hormuz_dependent_exporters), then by country. Mixed ports (Jubail, Jebel Ali, Umm Qasr, Ras Laffan
 *   LNG, Bandar-e Pars…) are excluded: they are in `region:persian_gulf` and inflate its tanker calls ~3×.
 * - Yanbu (Saudi Red Sea): both Saudi Red Sea ports. Egypt's Ras Gharib and Sudan's Bashayer are not Gulf bypasses
 *   and are excluded (they are in `region:red_sea`).
 * - Fujairah (UAE Gulf of Oman): ADCOP outlet but mostly a product/bunkering hub; shown separately, never summed.
 * - Combined Gulf + Yanbu: the union of the first two, which share no member (checked).
 */
export function portGroups(ports: PortMeta[]): PortGroup[] {
  const gulfExport = ports.filter(p => p.region_id === 'persian_gulf' && p.role === 'crude_export')
  const yanbu = ports.filter(p => p.iso3 === 'SAU' && p.region_id === 'red_sea')
  const byCountry = [...new Set(gulfExport.map(p => p.iso3))].map(iso3 => ({
    id: `gulf_export:${iso3}`, label: `${COUNTRY[iso3] ?? iso3} · Gulf terminals`, note: '',
    members: gulfExport.filter(p => p.iso3 === iso3)
  })).sort((a, b) => a.label.localeCompare(b.label))
  const groups: PortGroup[] = [
    { id: GROUP.gulf, label: 'Persian Gulf crude export terminals', note: 'Inside Hormuz: needs the strait to reach open sea.', members: gulfExport },
    ...byCountry,
    { id: GROUP.yanbu, label: 'Yanbu · Saudi Red Sea', note: 'East-West pipeline outlet; bypasses Hormuz.', members: yanbu },
    {
      id: GROUP.fujairah,
      label: 'Fujairah · UAE Gulf of Oman',
      note: 'ADCOP pipeline outlet and bunkering/product hub; bypasses Hormuz. Not summed with crude terminals.',
      members: ports.filter(p => p.iso3 === 'ARE' && p.region_id === 'gulf_of_oman')
    },
    {
      id: GROUP.combined,
      label: 'Combined · Gulf terminals + Yanbu',
      note: 'Combined loading activity of the Gulf crude terminals and Yanbu (no shared terminal). Activity, not exports.',
      members: disjointUnion(
        gulfExport,
        yanbu
      )
    }
  ]
  for (const g of groups) if (g.members.some(p => p.iso3 === 'IRN')) g.note = `${g.note ? `${g.note} ` : ''}Iranian loadings are largely AIS-dark; PortWatch sees few of them.`
  return groups.filter(g => g.members.length)
}

/** Union of two terminal sets that must not overlap: a shared terminal would be counted twice. */
export function disjointUnion(a: PortMeta[], b: PortMeta[]): PortMeta[] {
  const ids = new Set(a.map(p => p.entity_id))
  const shared = b.filter(p => ids.has(p.entity_id))
  if (shared.length) throw new Error(`Overlapping terminal groups: ${shared.map(p => p.entity_name).join(', ')}`)
  return a.length && b.length ? [...a, ...b] : []
}

// ---------------------------------------------------------------------------------------------------------------
// Saudi cross-check: PortWatch loading activity vs JODI and partner-reported imports (monthly, all existing data)

export type CrossCheckMonth = {
  month: string
  /** PortWatch modelled loading, mean t/day; null when any day of the month is unobserved. */
  saudiGulfT: number | null; yanbuT: number | null
  /** JODI Saudi crude exports, kb/d (official, exporter-reported). */
  jodiKbd: number | null
  /** Crude imports from Saudi Arabia reported by a fixed panel of importers (customs), tonnes in the month. */
  partnerT: number | null
  /** Each series as % of its own pre-Hormuz-year monthly mean: unit-free, no barrel conversion. */
  pwPct: number | null; jodiPct: number | null; partnerPct: number | null
}

export type CrossCheckStatus = 'ais_gap_suspected' | 'consistent' | 'insufficient'
export type SaudiCrossCheck = {
  window: { from: string; to: string } | null
  panel: string[]
  months: CrossCheckMonth[]
  status: CrossCheckStatus
  /** Latest month with both PortWatch and JODI, the basis of `status`. */
  basisMonth: string | null
  detail: string
}

const meanOf = (values: Array<number | null | undefined>) => {
  const nums = values.filter((v): v is number => typeof v === 'number')
  return nums.length ? nums.reduce((a, b) => a + b, 0) / nums.length : null
}
const monthsBetween = (from: string, to: string) => {
  const out: string[] = []
  for (let y = +from.slice(
    0,
    4
  ), m = +from.slice(
    5,
    7
  ); `${y}-${String(m).padStart(
    2,
    '0'
  )}` <= to; m === 12 ? (y++, m = 1) : m++) out.push(`${y}-${String(m).padStart(
    2,
    '0'
  )}`)
  return out
}

/** Partner imports from one exporter: a fixed panel of reporters present in every month, aggregates' members dropped. */
export function partnerPanel(pairs: Array<{
  dir: string;
  cp: string;
  period: string;
  importer: { t: number } | null;
  withinAggregate: string | null
}>, months: string[]) {
  const by = new Map<string, Map<string, number>>()
  for (const p of pairs) {
    if (p.dir !== 'out' || !p.importer || p.withinAggregate || !months.includes(p.period)) continue
    const m = by.get(p.cp) ?? new Map<string, number>()
    m.set(p.period, (m.get(p.period) ?? 0) + p.importer.t)
    by.set(p.cp, m)
  }
  const panel = [...by].filter(([, m]) => months.every(k => m.has(k))).map(([cp]) => cp).sort()
  const totals = new Map(months.map(k => [k, panel.reduce((a, cp) => a + by.get(cp)!.get(k)!, 0)]))
  return { panel, totals }
}

/**
 * PortWatch Saudi loadings (Gulf terminals + Yanbu) against JODI Saudi crude exports. Each is indexed to its own
 * pre-Hormuz-year mean, so no unit conversion is needed. PortWatch under 25% of normal while JODI is at 50% or more
 * means PortWatch is missing loadings that happened: an AIS coverage problem, not a confirmed stop.
 */
export function saudiCrossCheck(input: {
  saudiGulf: Map<string, number | null>; yanbu: Map<string, number | null>; jodi: Map<string, number>
  partner: { panel: string[]; totals: Map<string, number> } | null; window: { from: string; to: string } | null; since: string
}): SaudiCrossCheck {
  const { saudiGulf, yanbu, jodi, partner, window, since } = input
  const all = [...new Set([...saudiGulf.keys(), ...yanbu.keys(), ...jodi.keys()])].filter(k => k >= since).sort()
  const pw = (k: string) => {
    const a = saudiGulf.get(k), b = yanbu.get(k)
    return a == null || b == null ? null : a + b
  }
  const base = window ? monthsBetween(window.from.slice(0, 7), window.to.slice(0, 7)) : []
  // Baselines use only complete calendar months inside the window.
  const monthEnd = (k: string) => new Date(Date.UTC(+k.slice(0, 4), +k.slice(5, 7), 0)).toISOString().slice(0, 10)
  const full = base.filter(k => `${k}-01` >= window!.from && monthEnd(k) <= window!.to)
  const pwBase = meanOf(full.map(pw)), jodiBase = meanOf(full.map(k => jodi.get(k) ?? null))
  const partnerBase = partner ? meanOf(full.map(k => partner.totals.get(k) ?? null)) : null
  const pct = (v: number | null | undefined, b: number | null) => v == null || !b ? null : v / b * 100
  const months: CrossCheckMonth[] = all.map(month => ({
    month, saudiGulfT: saudiGulf.get(month) ?? null, yanbuT: yanbu.get(month) ?? null, jodiKbd: jodi.get(month) ?? null,
    partnerT: partner?.totals.get(month) ?? null,
    pwPct: pct(pw(month), pwBase), jodiPct: pct(jodi.get(month), jodiBase), partnerPct: pct(partner?.totals.get(month), partnerBase)
  }))
  const basis = [...months].reverse().find(m => m.pwPct != null && m.jodiPct != null) ?? null
  let status: CrossCheckStatus = 'insufficient'
  let detail = 'No month has both complete PortWatch days and a JODI value; cannot cross-check.'
  if (basis) {
    const gap = basis.pwPct! < 25 && basis.jodiPct! >= 50
    status = gap ? 'ais_gap_suspected' : 'consistent'
    detail = gap
      ? `${basis.month}: PortWatch sees Saudi loadings at ${basis.pwPct!.toFixed(0)}% of normal, JODI reports exports at ${basis.jodiPct!.toFixed(0)}%. PortWatch is missing loadings that took place: AIS coverage problem suspected, not a confirmed stop.`
      : `${basis.month}: PortWatch Saudi loadings ${basis.pwPct!.toFixed(0)}% of normal, JODI exports ${basis.jodiPct!.toFixed(0)}%. No sign of a PortWatch coverage gap at this resolution.`
  }
  return { window, panel: partner?.panel ?? [], months, status, basisMonth: basis?.month ?? null, detail }
}

// ---------------------------------------------------------------------------------------------------------------
// Data-quality flags: computed once on the server, read by the page and the Market Pulse summary alike

export type QualityFlag = {
  entityId: string
  /** ais_gap_suspected: a terminal looks silent while independent statistics say cargo kept moving (Yanbu).
   *  ais_undercoverage_suspected: Hormuz AIS-visible transits far below normal; dark transits are not observed. */
  kind: 'ais_gap_suspected' | 'ais_undercoverage_suspected'
  /** First affected day; readings and chart points on or after it carry the flag. */
  since: string
  /** True for groups that only contain the affected terminals as members (e.g. Combined Gulf + Yanbu). */
  inherited: boolean
  detail: string
}

/**
 * The Hormuz undercoverage flag (see hormuzFlag) and the Yanbu AIS-gap verdict, propagated to every terminal group that
 * contains all Yanbu terminals (Yanbu itself and Combined Gulf + Yanbu). Values stay as published; the flags say they
 * may understate activity from `since` on.
 */
export function qualityFlags(ports: ShippingEntity[], check: SaudiCrossCheck | null, chokepoints: ShippingEntity[] = [], windows: BaselineWindow[] = []): QualityFlag[] {
  const hormuz = hormuzFlag(chokepoints, windows)
  return [...hormuz ? [hormuz] : [], ...yanbuFlags(ports, check)]
}

function yanbuFlags(ports: ShippingEntity[], check: SaudiCrossCheck | null): QualityFlag[] {
  const yanbu = ports.find(p => p.id === GROUP.yanbu)
  if (!yanbu || check?.status !== 'ais_gap_suspected') return []
  const since = yanbu.coverage.silentSince ?? (check.basisMonth ? `${check.basisMonth}-01` : '')
  if (!since) return []
  return ports.filter(p => yanbu.members.every(m => p.members.some(x => x.id === m.id))).map(p => {
    const inherited = p.id !== GROUP.yanbu
    return {
      entityId: p.id, kind: 'ais_gap_suspected', since, inherited,
      detail: inherited
        ? `Includes Yanbu, where an AIS coverage gap is suspected since ~${since}: combined activity may be understated. Values as published by PortWatch.`
        : `AIS coverage gap suspected since ~${since}: near-zero values are not a confirmed stop. ${check.detail}`
    }
  })
}

export const HORMUZ = 'chokepoint6'
/** Hormuz AIS-visible tanker transits under this % of pre-Hormuz normal raise the undercoverage flag. */
export const HORMUZ_UNDERCOVERAGE_PCT = 50

/**
 * Suspected AIS undercoverage at Hormuz: while the strait is disrupted many tankers
 * cross with AIS off, so PortWatch's AIS-visible count falls much further than physical oil flows. The flag only
 * qualifies the reading; values stay as published and no corrected volume is derived.
 */
export function hormuzFlag(chokepoints: ShippingEntity[], windows: BaselineWindow[]): QualityFlag | null {
  const e = chokepoints.find(c => c.id === HORMUZ)
  const win = windows.find(w => w.id === 'pre_hormuz')
  const r = e && win ? reading(e, 'tanker', 'pre_hormuz') : null
  if (!e || !win || r?.pct == null || r.pct >= HORMUZ_UNDERCOVERAGE_PCT) return null
  return {
    entityId: e.id,
    kind: 'ais_undercoverage_suspected',
    since: win.eventStart,
    inherited: false,
    detail: `AIS undercoverage suspected: AIS-visible tanker transits are ${r.pct.toFixed(r.pct < 10 ? 1 : 0)}% of pre-disruption normal (7-day mean to ${r.date}). `
      + 'Tankers crossing with AIS off are not observed, so this is not an equivalent reduction in physical oil flows and not a confirmed closure. Values as published by PortWatch; no corrected volume is estimated.'
  }
}

/** The flag that applies to an entity on a given day (or the latest one when no date is given), optionally of one kind. */
export function flagFor(flags: QualityFlag[] | undefined, entityId: string, date?: string, kind?: QualityFlag['kind']): QualityFlag | null {
  return flags?.find(f => f.entityId === entityId && (date == null || date >= f.since) && (kind == null || f.kind === kind)) ?? null
}

/**
 * Splits wide chart columns at a flag's start so the affected stretch can be drawn dashed: `key` keeps values before
 * `since`, `key__gap` holds values from the last point before `since` onward (one shared point keeps the line joined).
 * Values are copied, never altered.
 */
export const GAP_SUFFIX = '__gap'
export function splitAtGap<T extends Record<string, unknown>>(rows: T[], keys: string[], since: string | null | undefined): T[] {
  if (!since || !keys.length) return rows
  const firstGap = rows.findIndex(r => String(r.date) >= since)
  if (firstGap < 0) return rows
  return rows.map((r, i) => {
    const out: Record<string, unknown> = { ...r }
    for (const k of keys) {
      out[`${k}${GAP_SUFFIX}`] = i >= firstGap - 1 ? r[k] ?? null : null
      if (i >= firstGap) out[k] = null
    }
    return out as T
  })
}

/**
 * Market Pulse summary: the same response with points cut to what `reading` needs. Each entity keeps everything from
 * 7 days before its oldest "latest 7-day mean" across metrics (and at least `days`), so latest and prior-week readings
 * are identical to the full page even when recent days are missing.
 */
export function summaryView(value: GulfShippingResponse, days = 21): GulfShippingResponse {
  const trim = (e: ShippingEntity) => {
    const latest = e.metrics.map(m => [...e.points].reverse().find(p => typeof p[`${m}_7d`] === 'number')?.date).filter((d): d is string => !!d)
    const candidates = [e.lastDate ? addDays(e.lastDate, -days) : '', ...latest.map(d => addDays(d, -7))].filter(Boolean).sort()
    const from = candidates[0] ?? ''
    return { ...e, points: e.points.filter(p => p.date >= from) }
  }
  return {
    ...value,
    chokepoints: value.chokepoints.map(trim),
    ports: value.ports.map(trim),
    crossCheck: value.crossCheck && {
      ...value.crossCheck,
      months: value.crossCheck.months.slice(-4)
    }
  }
}

/** status / lastAttemptAt: the collector's latest attempt for this dataset ('ok' | 'partial' | 'failed'). */
export type DatasetInfo = { lastDate: string; lastSuccessAt: string; sourceUpdatedAt: string; status?: string; lastAttemptAt?: string }
export type GulfShippingResponse = {
  loadedAt: string; error: string | null; attribution: string
  windows: BaselineWindow[]; provisionalDays: number; freshnessDays: number
  datasets: Record<'chokepoints' | 'ports', DatasetInfo>
  chokepoints: ShippingEntity[]; ports: ShippingEntity[]
  crossCheck: SaudiCrossCheck | null
  crossCheckError: string | null
  /** Data-quality flags per entity (see qualityFlags); identical in the full and summary views. */
  flags: QualityFlag[]
}

/**
 * A PortWatch dataset whose latest collection failed keeps its last committed days: newer days are missing, not zero,
 * until a run succeeds. null when the latest attempt succeeded (or the status is unknown).
 */
export function collectionIssue(info: DatasetInfo): string | null {
  if (info.status !== 'failed') return null
  const attempt = info.lastAttemptAt ? ` on ${info.lastAttemptAt.slice(0, 10)}` : ''
  return `latest PortWatch collection failed${attempt}; data through ${info.lastDate || 'unknown'}, newer days not collected yet (missing, not zero)`
}

/** "Updated" for the page header: the older of the two PortWatch datasets' last successful collection; '' if unknown. */
export function collectorUpdatedAt(data: GulfShippingResponse | undefined | null): string {
  const times = data ? [data.datasets.chokepoints.lastSuccessAt, data.datasets.ports.lastSuccessAt] : []
  return times.every(Boolean) ? [...times].sort()[0] : ''
}
