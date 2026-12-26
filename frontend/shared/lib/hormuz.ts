// Hormuz Supply Disruption on Market Pulse: the data-backed parts of the two UKMTO
// dashboards (Transit Overview and Maritime Incidents). Transits are IMF PortWatch AIS estimates for the
// Strait of Hormuz chokepoint, labelled as a proxy, never as UKMTO counts. Incidents are NGA navigational warnings
// whose own area heading is the Persian Gulf, Strait of Hormuz or Gulf of Oman; every class below comes from the
// warning's wording, not from attribution, threat assessment or market inference.

export const DAY = 86_400_000

// ---------------------------------------------------------------------------------------------------------------
// Transits (PortWatch chokepoint6)

export const VESSEL_CLASSES = [
  { key: 'n_tanker', label: 'Tanker', color: '#f5b942' },
  { key: 'n_container', label: 'Container', color: '#4cc9f0' },
  { key: 'n_dry_bulk', label: 'Dry bulk', color: '#a78bfa' },
  { key: 'n_general_cargo', label: 'General cargo', color: '#5eead4' },
  { key: 'n_roro', label: 'Ro-ro', color: '#94a3b8' }
] as const
export type VesselClassKey = typeof VESSEL_CLASSES[number]['key']

export type TransitRow = {
  /** observed: PortWatch published a row for the day (a published 0 is a count); false: no row, never treated as 0. */
  date: string; observed: boolean; provisional: boolean; revised: boolean
  n_tanker: number | null; n_container: number | null; n_dry_bulk: number | null; n_general_cargo: number | null; n_roro: number | null
  n_total: number | null; capacity_tanker: number | null
  n_tanker_7d: number | null; n_tanker_30d: number | null; n_total_7d: number | null; n_total_30d: number | null
  capacity_tanker_7d: number | null; n_tanker_7d_yoy_pct: number | null
}

export type Comparison = { value: number | null; reference: number | null; pct: number | null; referenceLabel: string }
export type TransitSummary = {
  latest: TransitRow
  tanker7d: Comparison; tanker30d: Comparison; tankerBaseline: Comparison; tankerYoy: Comparison
  total7d: Comparison; capacityBaseline: Comparison
  baseline: { from: string; to: string; days: number } | null
}

const iso = (ms: number) => new Date(ms).toISOString().slice(0, 10)
export const addDays = (date: string, days: number) => iso(Date.parse(`${date}T00:00:00Z`) + days * DAY)
const pct = (value: number | null, reference: number | null) =>
  value == null || reference == null || reference <= 0 ? null : (value / reference - 1) * 100

/** Mean of observed daily values in [from, to]; null unless every calendar day in the window was observed. */
export function windowMean(rows: TransitRow[], field: keyof TransitRow, from: string, to: string) {
  const expected = Math.round((Date.parse(to) - Date.parse(from)) / DAY) + 1
  const values = rows.filter(r => r.date >= from && r.date <= to && r.observed).map(r => r[field]).filter((v): v is number => typeof v === 'number')
  return values.length === expected && expected > 0 ? values.reduce((a, b) => a + b, 0) / values.length : null
}

/**
 * Stat cards. The 7/30-day means are PortWatch-derived columns (blank unless every day is present); the preceding
 * period is the same column 7 or 30 days earlier. The baseline is the 365 days before PortWatch's own Hormuz
 * disruption start, so the closure does not dilute it the way the trailing-year z-score does.
 */
export function transitSummary(rows: TransitRow[], disruptionStart: string | null): TransitSummary | null {
  const observed = rows.filter(r => r.observed && r.n_tanker != null)
  const latest = observed.at(-1)
  if (!latest) return null
  const at = (days: number) => rows.find(r => r.date === addDays(latest.date, -days)) ?? null
  const prior7 = at(7), prior30 = at(30)
  const compare = (value: number | null, reference: number | null, referenceLabel: string): Comparison => ({
    value,
    reference,
    pct: pct(
      value,
      reference
    ),
    referenceLabel
  })
  let baseline: TransitSummary['baseline'] = null
  let tankerBase: number | null = null, capacityBase: number | null = null, totalBase: number | null = null
  if (disruptionStart) {
    const from = addDays(disruptionStart, -365), to = addDays(disruptionStart, -1)
    tankerBase = windowMean(rows, 'n_tanker', from, to)
    capacityBase = windowMean(rows, 'capacity_tanker', from, to)
    totalBase = windowMean(rows, 'n_total', from, to)
    if (tankerBase != null) baseline = { from, to, days: 365 }
  }
  const yoyReference = latest.n_tanker_7d != null && latest.n_tanker_7d_yoy_pct != null && latest.n_tanker_7d_yoy_pct > -100
    ? latest.n_tanker_7d / (1 + latest.n_tanker_7d_yoy_pct / 100) : null
  return {
    latest, baseline,
    tanker7d: compare(latest.n_tanker_7d, prior7?.n_tanker_7d ?? null, 'preceding 7 days'),
    tanker30d: compare(latest.n_tanker_30d, prior30?.n_tanker_30d ?? null, 'preceding 30 days'),
    tankerBaseline: compare(latest.n_tanker_7d, tankerBase, 'pre-disruption year'),
    tankerYoy: compare(latest.n_tanker_7d, yoyReference, 'same 7 days, 364 days earlier'),
    total7d: compare(latest.n_total_7d, totalBase, 'pre-disruption year'),
    capacityBaseline: compare(latest.capacity_tanker_7d, capacityBase, 'pre-disruption year')
  }
}

/** PortWatch publishes weekly (Tuesday, data through the previous weekend); a fetch older than this missed a release. */
export const COLLECTOR_STALE_DAYS = 8

export type TransitFreshness = {
  latestObservation: string; lastFetch: string; sourceUpdatedAt: string
  /** Days between the latest observation and our fetch: PortWatch's own publication lag at collection time. */
  sourceLagDays: number | null
  /** Days since our last successful fetch: collector lag. */
  collectorAgeDays: number | null
  observationAgeDays: number | null
  provisionalFrom: string; revisedDays: number
  /** Days in the window with no PortWatch row (not zero), and days published as zero vessels of every class. */
  missingDays: string[]; allZeroDays: string[]
  state: 'current' | 'collector_stale' | 'source_lag'
}

const daysBetween = (from: string, to: number) => from ? Math.floor((to - Date.parse(`${from.slice(0, 10)}T00:00:00Z`)) / DAY) : null

/**
 * Separates our collector's lag from PortWatch's publication lag. collector_stale: no successful fetch within a
 * weekly release cycle, so newer upstream days may exist. source_lag: we fetched recently but the newest day
 * PortWatch had published was already older than its freshness window.
 */
export function transitFreshness(data: Pick<HormuzResponse['transits'], 'rows' | 'lastDate' | 'lastSuccessAt' | 'sourceUpdatedAt' | 'provisionalDays' | 'freshnessDays'>,
  now: number, windowDays = 90): TransitFreshness {
  const fetchedAt = data.lastSuccessAt ? Date.parse(data.lastSuccessAt) : NaN
  const collectorAgeDays = Number.isFinite(fetchedAt) ? Math.floor((now - fetchedAt) / DAY) : null
  const sourceLagDays = Number.isFinite(fetchedAt) ? daysBetween(data.lastDate, fetchedAt) : null
  const observationAgeDays = daysBetween(data.lastDate, now)
  const recent = data.rows.filter(r => r.date > addDays(data.lastDate, -windowDays) && r.date <= data.lastDate)
  const state = collectorAgeDays == null || collectorAgeDays > COLLECTOR_STALE_DAYS ? 'collector_stale'
    : observationAgeDays != null && observationAgeDays > data.freshnessDays ? 'source_lag' : 'current'
  return {
    latestObservation: data.lastDate, lastFetch: data.lastSuccessAt, sourceUpdatedAt: data.sourceUpdatedAt,
    sourceLagDays, collectorAgeDays, observationAgeDays,
    provisionalFrom: data.lastDate ? addDays(data.lastDate, -data.provisionalDays + 1) : '',
    revisedDays: recent.filter(r => r.revised).length,
    missingDays: recent.filter(r => !r.observed).map(r => r.date),
    allZeroDays: recent.filter(r => r.observed && r.n_total === 0).map(r => r.date),
    state
  }
}

// ---------------------------------------------------------------------------------------------------------------
// Incidents (NGA navigational warnings)

export type HormuzArea = 'Strait of Hormuz' | 'Gulf of Oman' | 'Persian Gulf'
export type NgaWarning = {
  record_id: string; warning_identifier: string; published_at: string; area_text: string; category: string
  text: string; coordinates: Array<[number, number]>; status: 'active' | 'cancelled' | 'unknown'
}

/** Narrowest NGA area heading wins, so "ARABIAN SEA, GULF OF OMAN, STRAIT OF HORMUZ" is a Hormuz notice. */
export function hormuzArea(areaText: string): HormuzArea | null {
  const text = areaText.toUpperCase()
  if (text.includes('STRAIT OF HORMUZ') || text.includes('HORMUZ STRAIT')) return 'Strait of Hormuz'
  if (text.includes('GULF OF OMAN')) return 'Gulf of Oman'
  if (text.includes('PERSIAN GULF') || text.includes('ARABIAN GULF')) return 'Persian Gulf'
  return null
}

/**
 * security: the warning states a security incident or hostile act against a vessel.
 * casualty: a named vessel sank, burned, drifted or was abandoned with no security cause stated.
 * security_warning: mines, GNSS interference or hazardous/military operations: a navigation warning, not an attack.
 * hazard: wrecks, derelicts, debris and containers not tied to a named vessel.
 * routine: survey, pipeline and underwater work, lights, buoys, cancellations.
 */
export type WarningKind = 'security' | 'casualty' | 'security_warning' | 'hazard' | 'routine'
export const KIND_LABEL: Record<WarningKind, string> = {
  security: 'Vessel security incident', casualty: 'Vessel casualty, cause not stated', security_warning: 'Mine / GNSS / hazardous-operations warning',
  hazard: 'Navigation hazard', routine: 'Routine notice'
}

const flat = (text: string) => text.toUpperCase().replace(/\s+/g, ' ')
// Acts against a vessel only: bare MISSILE/EXPLOSIVE wording also appears in firing-exercise warnings.
const SECURITY = /SUFFERED (?:A )?SECURITY INCIDENT|\bATTACKED\b|\bUNDER ATTACK\b|\bSTRUCK BY\b|\bHIJACKED\b|\bSEIZED\b|\bBOARDED BY\b|\bEXPLOSION (?:ON|ABOARD)\b/
const CASUALTY_CATEGORY = /CASUALTY|ABANDONED|WRECK|DERELICT|DISTRESS|AGROUND/
const CASUALTY_STATE = /\bSANK\b|\bSUNK\b|\bSINKING\b|\bON FIRE\b|\bADRIFT\b|\bDISABLED\b|\bABANDONED\b|\bAGROUND\b|SPILLING OIL|\bCOLLISION\b/
const SECURITY_WARNING = /\bMINES?\b|\bGPS\b|\bGNSS\b|JAMMING|INTERFERENCE|HAZARDOUS OPERATIONS|MILITARY|GUNNERY|MISSILE FIRING|ROCKET/
const HAZARD = /WRECK|DERELICT|DEBRIS|CONTAINER|ADRIFT|OBSTRUCTION|SUBMERGED|LIFEBOAT/
const STOP = 'SUFFERED|ON FIRE|SANK|IS|ADRIFT|ANCHORED|DISABLED|ABANDONED|AGROUND|REPORTED|WAS|IN'
const NAME = new RegExp(`\\b(?:M/V|M/T|MV|MT|VESSEL|TANKER|BARGE|TUG|DHOW|F/V)\\s+(?!(?:${STOP})\\b)([A-Z0-9][A-Z0-9 .'\\-]*?)\\s*(?=\\b(?:${STOP})\\b|,)`)

export function vesselName(text: string): string | null {
  return NAME.exec(flat(text))?.[1].trim() || null
}

export function classifyWarning(w: Pick<NgaWarning, 'text' | 'category'>): WarningKind {
  const text = flat(w.text), category = w.category.toUpperCase()
  if (/^CANCEL/.test(category)) return 'routine'
  if (SECURITY.test(text)) return 'security'
  if (CASUALTY_STATE.test(text) && vesselName(text) && (CASUALTY_CATEGORY.test(category) || /\bSANK\b|ON FIRE/.test(text))) return 'casualty'
  if (SECURITY_WARNING.test(category) || SECURITY_WARNING.test(text)) return 'security_warning'
  if (HAZARD.test(category) || HAZARD.test(text)) return 'hazard'
  return 'routine'
}

/** Most severe vessel state stated anywhere in the event's notices. */
export type Outcome = 'sank' | 'fire' | 'disabled' | 'abandoned' | 'anchored' | 'not_stated'
export const OUTCOME_RANK: Outcome[] = ['sank', 'fire', 'disabled', 'abandoned', 'anchored', 'not_stated']
export const OUTCOME_LABEL: Record<Outcome, string> = {
  sank: 'Sank', fire: 'On fire', disabled: 'Disabled / adrift', abandoned: 'Abandoned', anchored: 'Anchored (damage not stated)', not_stated: 'State not stated'
}
export const OUTCOME_COLOR: Record<Outcome, string> = {
  sank: '#f87171', fire: '#fb923c', disabled: '#f5b942', abandoned: '#e879f9', anchored: '#4cc9f0', not_stated: '#94a3b8'
}
/** Outcomes that state physical damage or loss of the vessel, not just its involvement. */
export const DAMAGE: ReadonlySet<Outcome> = new Set(['sank', 'fire', 'disabled', 'abandoned'])

export function outcomesOf(text: string, category = ''): Outcome[] {
  const t = flat(text), out: Outcome[] = []
  if (/\bSANK\b|\bSUNK\b|\bSINKING\b/.test(t)) out.push('sank')
  if (/\bON FIRE\b/.test(t)) out.push('fire')
  if (/\bDISABLED\b|\bADRIFT\b|NOT UNDER COMMAND/.test(t)) out.push('disabled')
  if (/\bABANDONED\b|CREW EVACUATED/.test(t) || /ABANDONED/.test(category.toUpperCase())) out.push('abandoned')
  if (/\bANCHORED\b/.test(t)) out.push('anchored')
  return out
}
const worst = (outcomes: Outcome[]) => OUTCOME_RANK.find(o => outcomes.includes(o)) ?? 'not_stated'

const MONTHS = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC']
/** Explicit occurrence date such as "... ON 12 OCT." Year comes from the publication; a later month means last year. */
export function statedDate(text: string, publishedAt: string): string | null {
  const m = /\bON (\d{1,2}) (JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\b/.exec(flat(text))
  if (!m) return null
  const published = new Date(publishedAt)
  const month = MONTHS.indexOf(m[2])
  const year = published.getUTCFullYear() - (month > published.getUTCMonth() ? 1 : 0)
  const date = new Date(Date.UTC(year, month, Number(m[1])))
  return date.getUTCDate() === Number(m[1]) ? iso(date.getTime()) : null
}

export type VesselEvent = {
  id: string; vessel: string | null; area: HormuzArea
  firstNotice: string; lastNotice: string; statedDate: string | null
  security: boolean; outcome: Outcome; outcomes: Outcome[]; spill: boolean; active: boolean
  position: [number, number] | null; positions: Array<[number, number]>
  notices: Array<NgaWarning & { kind: WarningKind; area: HormuzArea }>
}

/**
 * One event per named vessel across all of its security/casualty notices (Cape Dao has seven: attacked, burning,
 * adrift, then three wreck positions). An unnamed vessel is its own event. Grouping is by name only; NGA gives no
 * IMO, so two vessels sharing a name would merge. Events are dated by their first NGA notice.
 */
export function vesselEvents(warnings: NgaWarning[]): VesselEvent[] {
  const groups = new Map<string, VesselEvent['notices']>()
  // A notice delivered twice (overlapping active/cancelled snapshots) counts once; the later copy wins.
  const unique = [...new Map(warnings.map(w => [w.record_id, w])).values()]
  for (const w of unique.sort((a, b) => a.published_at.localeCompare(b.published_at))) {
    const area = hormuzArea(w.area_text)
    const kind = classifyWarning(w)
    if (!area || (kind !== 'security' && kind !== 'casualty')) continue
    const key = vesselName(w.text) ?? `record:${w.record_id}`
    groups.set(key, [...(groups.get(key) ?? []), { ...w, kind, area }])
  }
  return [...groups.entries()].map(([key, notices]) => {
    const outcomes = OUTCOME_RANK.filter(o => notices.some(n => outcomesOf(n.text, n.category).includes(o)))
    const positions = notices.flatMap(n => n.coordinates.slice(0, 1))
    const stated = notices.map(n => statedDate(n.text, n.published_at)).filter((d): d is string => !!d).sort()[0] ?? null
    return {
      id: key, vessel: key.startsWith('record:') ? null : key, area: notices[0].area,
      firstNotice: notices[0].published_at, lastNotice: notices.at(-1)!.published_at, statedDate: stated,
      security: notices.some(n => n.kind === 'security'), outcome: worst(outcomes), outcomes,
      spill: notices.some(n => /SPILLING OIL|OIL SPILL/.test(flat(n.text))), active: notices.some(n => n.status === 'active'),
      position: positions[0] ?? null, positions, notices
    }
  }).sort((a, b) => b.firstNotice.localeCompare(a.firstNotice))
}

export type WeekRow = { week: string; securityDamage: number; securityOther: number; casualty: number; warnings: number; retained: boolean }

/** Monday (UTC) of the week containing the date. */
export function weekStart(date: string) {
  const ms = Date.parse(`${date.slice(0, 10)}T00:00:00Z`)
  return iso(ms - ((new Date(ms).getUTCDay() + 6) % 7) * DAY)
}

/**
 * Events per week by first notice, and mine/GNSS/hazardous-operations warnings by publication. Weeks ending before
 * the ledger's first collection are `retained`: rebuilt from NGA's cancelled-warning list, whose retention is not
 * documented, so they can undercount.
 */
export function weeklyCounts(events: VesselEvent[], warnings: NgaWarning[], end: string, weeks: number, collectedFrom: string | null): WeekRow[] {
  const last = weekStart(end)
  const rows = Array.from({ length: weeks }, (_, i): WeekRow => {
    const week = addDays(last, (i - weeks + 1) * 7)
    return { week, securityDamage: 0, securityOther: 0, casualty: 0, warnings: 0, retained: !!collectedFrom && addDays(week, 6) < collectedFrom.slice(0, 10) }
  })
  const byWeek = new Map(rows.map(r => [r.week, r]))
  for (const e of events) {
    const row = byWeek.get(weekStart(e.firstNotice))
    if (!row) continue
    if (!e.security) row.casualty++
    else if (DAMAGE.has(e.outcome)) row.securityDamage++
    else row.securityOther++
  }
  for (const w of warnings) {
    const row = byWeek.get(weekStart(w.published_at))
    if (row && hormuzArea(w.area_text) && classifyWarning(w) === 'security_warning') row.warnings++
  }
  return rows
}

// ---------------------------------------------------------------------------------------------------------------
// API payload (server/hormuz.ts)

export type SourceState = { source: string; label: string; status: string; detail: string; lastSuccess: string; checkedAt: string }
/** Exact facts of the latest failed NGA poll (state/nga_health.json last_failure). */
export type PollFailure = { kind: string; http_status: number | null; message: string; at: string; url: string; retry_after: string }
export type HormuzResponse = {
  loadedAt: string
  transits: {
    error: string | null; rows: TransitRow[]; firstDate: string; lastDate: string; provisionalDays: number; freshnessDays: number
    sourceUpdatedAt: string; lastSuccessAt: string; attribution: string
    disruption: { name: string; from: string; to: string; description: string } | null
  }
  incidents: {
    error: string | null; warnings: NgaWarning[]; collectedFrom: string | null; checkedAt: string; pollStatus: string; latestPublication: string
    lastSuccessAt: string; stale: boolean; failure: PollFailure | null; failingSince: string
  }
  gated: SourceState[]
}
