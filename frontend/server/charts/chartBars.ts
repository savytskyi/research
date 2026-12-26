import instrumentSpecs from '../../../backend/markets/instrument_specs.json' with { type: 'json' }
/**
 * Continuous front-month futures bars for the shared chart system (/api/charts/futures-bars?product=CL&interval=1d|15m).
 *
 * Inputs (IBKR DuckDB, read-only): futures_daily_bars (IBKR daily bar per contract and session, TRADES, use_rth=0) and
 * futures_intraday_bars (15-min TRADES bars), both written by pricing/.
 *
 * Rules:
 * - Daily: per session the front contract is the collected contract with the nearest last trade day not before the
 *   session. A session is published only when that contract is provably the nearest listed one: the previous
 *   delivery month was collected too and expired before the session. Earlier sessions (before collection covered
 *   consecutive contracts) are left out rather than labelled with a back month. A session whose front contract has no
 *   bar is a gap; another contract is never substituted.
 * - Intraday: the front series of weeklyPrice.frontSeries (same roll rule; a roll happens after the expiring
 *   contract's final bar).
 * - Prices are unadjusted: a roll shows the spread between contracts. Every roll is returned so charts can mark it.
 *
 * What a bar is (returned in `quality` so charts can say it):
 * - IBKR historical TRADES bars of one listed contract: IBKR's aggregation of exchange trades, not reconstructed from
 *   periodic snapshots. Daily close is the value IBKR reports and can be the exchange settlement. Volume is the front
 *   contract's own traded volume as IBKR reports it (contracts), not the volume of all months, and can differ from
 *   CME cleared volume (IBKR historical data may leave out some off-book trade types).
 * - Daily bars cover the full Globex session (use_rth=0: 18:00 New York on the previous day to 17:00), dated by the
 *   CME trade date. Only completed sessions are stored by pricing/futures_history.py; IBKR revisions are counted.
 * - Intraday bars are 15-minute TRADES bars (UTC start) of the front contracts the intraday collector requests; the
 *   front is the nearest collected contract (not proven against the listed curve as daily sessions are).
 * - Weekday gaps are classified: US exchange holidays are expected closures, any other weekday gap is unexplained.
 *
 * Read through this module only: the frontend sees this JSON shape, never the database (DuckDB migration safe).
 */
import { pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { frontSeries, isoDay, type IntradayRow } from '../markets/weeklyPrice.ts'

export type BarInterval = '1d' | '15m'

export type ChartBar = { t: string; o: number | null; h: number | null; l: number | null; c: number; v: number | null; contract: string }

export type FuturesBarsResponse = {
  product: string
  name: string
  unit: string
  interval: BarInterval
  /** Exchange zone for intraday labels. */
  timezone: string
  bars: ChartBar[]
  rolls: Array<{ t: string; from: string; to: string }>
  /** Sessions before this date are omitted: the nearest contract was not collected. */
  coverageStart: string | null
  source: string
  quality: BarQuality
  error: string | null
}

/** Provenance and completeness of the returned bars (engine-neutral; shown under charts). */
export type BarQuality = {
  /** 'exchange-trades-bars': IBKR TRADES bars per contract (not snapshot-derived, not settlement prices). */
  basis: 'exchange-trades-bars'
  description: string
  session: string
  priceClose: string
  volume: string
  frontRule: string
  adjustment: 'unadjusted'
  /** True when the front month of every published bar is proven nearest listed (daily); false for intraday. */
  frontVerified: boolean
  singleContract?: boolean
  /** Daily only: sessions are stored after they complete. */
  completedSessionsOnly: boolean
  lastBar: string | null
  /** Weekday dates between consecutive bars on US exchange holidays (expected closures). */
  holidayGaps: string[]
  /** Weekday dates between consecutive bars that are not exchange holidays (unexplained missing sessions). */
  missingSessions: string[]
  /** Sessions in coverage where another contract has a bar but the front contract has none (left as gaps). */
  missingFrontBars: string[]
  /** Bars IBKR later returned with different values (daily, stored revision count > 0). */
  revisedBars: number
  /** Rows dropped because their time repeated (none expected: the store keys bars by contract and time). */
  duplicateBars: number
}

export type DailyBarRow = {
  session_date: string; contract_id: string; delivery_month: string; expiration_date: string
  open: number | null; high: number | null; low: number | null; close: number | null; volume: number | null
  revisions?: number
}

export const PRODUCTS: Record<string, string> = {
  CL: 'WTI crude (NYMEX CL)', BZ: 'Brent last day financial (NYMEX BZ)', HO: 'NY Harbor ULSD (NYMEX HO)',
  RB: 'RBOB gasoline (NYMEX RB)', MCL: 'Micro WTI (NYMEX MCL)',
  NG: 'Henry Hub natural gas (NYMEX NG)', HG: 'Copper (COMEX HG)',
  GC: 'Gold (COMEX GC)', SI: 'Silver (COMEX SI)',
  ZC: 'Corn (CBOT ZC)', ZW: 'Chicago SRW wheat (CBOT ZW)', ZS: 'Soybeans (CBOT ZS)',
}
const GRAINS = new Set(['ZC', 'ZW', 'ZS'])
const COMMODITY_HISTORY = new Set(['NG', 'HG', 'GC', 'SI', ...GRAINS])
const FUTURE_SPECS: Record<string, { quote_unit: string }> = instrumentSpecs.futures
export const futuresUnit = (product: string) => FUTURE_SPECS[product]?.quote_unit?.replace('US cents/', 'US¢/') ?? 'USD/barrel'
const EXCHANGE_TZ = 'America/New_York'

export function rollsOf(bars: ChartBar[]): FuturesBarsResponse['rolls'] {
  const out: FuturesBarsResponse['rolls'] = []
  for (let i = 1; i < bars.length; i++) if (bars[i].contract !== bars[i - 1].contract) out.push({
    t: bars[i].t,
    from: bars[i - 1].contract,
    to: bars[i].contract
  })
  return out
}

const DAILY_QUALITY = {
  basis: 'exchange-trades-bars' as const,
  description: 'IBKR historical TRADES bars of the front contract (IBKR aggregation of exchange trades; not built from snapshots).',
  session: 'Full CME Globex session (18:00 New York on the previous day to 17:00), dated by trade date; completed sessions only.',
  priceClose: 'Daily close is reported by IBKR and can be the exchange settlement when available.',
  volume: 'Front contract only, contracts traded as reported by IBKR; not all months, may differ from CME cleared volume.',
  frontRule: 'Nearest listed contract not past its last trade day; rolls the session after expiry; sessions before collection covered consecutive months are omitted.',
  adjustment: 'unadjusted' as const,
  frontVerified: true,
  completedSessionsOnly: true,
}
const INTRADAY_QUALITY = {
  ...DAILY_QUALITY,
  description: 'IBKR historical 15-minute TRADES bars of the front contract. New pulls use a rolling request window.',
  priceClose: 'Close is the final trade in the bar as reported by IBKR.',
  session: 'Bars start on the quarter hour (UTC), labelled in New York time; Globex pauses 17:00–18:00 New York and at weekends.',
  volume: 'Front contract only, contracts traded in the 15 minutes as reported by IBKR.',
  frontRule: 'Nearest collected contract not past its last trade day; after its final bar on expiry day the next contract continues.',
  frontVerified: false,
  completedSessionsOnly: false,
}

function quality(base: typeof DAILY_QUALITY, bars: ChartBar[], extra: Partial<BarQuality> = {}): BarQuality {
  return { ...base, lastBar: bars.at(-1)?.t ?? null, holidayGaps: [], missingSessions: [], missingFrontBars: [], revisedBars: 0, duplicateBars: 0, ...extra }
}

// Bars are in ibkr.duckdb (options/storage_map.py), read by `python -m backend.markets.pricing.chart_bars_rows` (the web server never
// opens a database itself). Until 2026-12-07 these charts read the legacy data/options/options.sqlite3 with node:sqlite,
// which the collectors no longer write, so they were always empty.
export const runChartBarsPython = pythonCli('', { maxBuffer: 64 * 1024 * 1024, timeout: 90_000 })

async function barQuery<T>(root: string, kind: 'daily' | 'intraday' | 'curve' | 'contracts' | 'front', product: string, run: PythonRunner, conId?: string, signal?: AbortSignal): Promise<T> {
  const stdout = await run(['-m', 'backend.markets.pricing.chart_bars_rows', kind, product, ...(conId ? [conId] : [])], root, undefined, signal)
  let envelope: { ok: true; data: T } | { ok: false; error: string }
  try {
    envelope = JSON.parse(stdout)
  } catch {
    throw new Error('bar query returned invalid JSON')
  }
  if (!envelope.ok) throw new Error(envelope.error)
  return envelope.data
}

async function barRows<T>(root: string, kind: 'daily' | 'intraday' | 'curve' | 'contracts',
  product: string, run: PythonRunner, conId?: string, signal?: AbortSignal): Promise<T[]> {
  return barQuery<T[]>(root, kind, product, run, conId, signal)
}

type FrontBars = { bars: ChartBar[]; coverageStart: string | null } &
  Pick<BarQuality, 'missingFrontBars' | 'revisedBars' | 'holidayGaps' | 'missingSessions'>

export async function loadFuturesBars(root: string, product: string, interval: string,
  run: PythonRunner = runChartBarsPython, conId?: string, signal?: AbortSignal): Promise<FuturesBarsResponse> {
  const name = PRODUCTS[product] ?? product
  const grain = GRAINS.has(product)
  const dailyQuality = grain ? { ...DAILY_QUALITY,
    session: 'CBOT Globex grain session, dated by trade date. Completed daily sessions only.',
    frontRule: 'Nearest listed delivery month through its last trade day. Coverage requires the preceding scheduled delivery contract.',
  } : DAILY_QUALITY
  const intradayQuality = grain ? { ...INTRADAY_QUALITY,
    session: 'Bars start on the quarter hour (UTC), labelled in Chicago time. CBOT grains have an overnight and daytime session.',
  } : INTRADAY_QUALITY
  const base = {
    product, name, unit: futuresUnit(product), interval: (interval === '15m' ? '15m' : '1d') as BarInterval,
    timezone: grain ? 'America/Chicago' : EXCHANGE_TZ, bars: [] as ChartBar[], rolls: [] as FuturesBarsResponse['rolls'], coverageStart: null as string | null,
    source: interval === '15m' ? 'IBKR 15-min TRADES bars (futures_intraday_bars)' : 'IBKR daily TRADES bars, all hours (futures_daily_bars)',
    quality: quality(interval === '15m' ? intradayQuality : dailyQuality, []),
  }
  if (!Object.hasOwn(PRODUCTS, product)) return { ...base, error: `Unknown product ${product}` }
  if (interval !== '1d' && interval !== '15m') return { ...base, error: `Unsupported interval ${interval}` }
  if (conId && !/^[1-9]\d{0,14}$/.test(conId)) return { ...base, error: 'Invalid IBKR contract ID' }
  try {
    if (conId) {
      const intraday = interval === '15m'
      const rows = intraday
        ? await barRows<IntradayRow>(root, 'intraday', product, run, conId, signal)
        : await barRows<DailyBarRow>(root, 'daily', product, run, conId, signal)
      const bars = rows.flatMap(row => {
        if (row.close == null) return []
        const t = 'bar_time' in row ? new Date(row.bar_time).toISOString() : `${row.session_date}T00:00:00.000Z`
        return [{ t, o: row.open, h: row.high, l: row.low, c: row.close, v: row.volume, contract: row.contract_id }]
      }).sort((a, b) => a.t.localeCompare(b.t))
      const report = quality(intraday ? intradayQuality : dailyQuality, bars, {
        singleContract: true, description: 'IBKR historical TRADES bars for one dated contract.',
        volume: 'Contracts traded in this dated contract, as reported by IBKR.',
        frontRule: 'Individual dated contract with no rolls or adjustments.',
        holidayGaps: [], missingSessions: [],
        revisedBars: rows.filter(row => 'revisions' in row && (row.revisions ?? 0) > 0).length,
      })
      return { ...base, name: bars[0]?.contract ?? name, bars, coverageStart: bars[0]?.t ?? null, quality: report, error: null }
    }
    if (interval === '15m') {
      const rows = await barRows<IntradayRow>(root, 'intraday', product, run, undefined, signal)
      const commodity = COMMODITY_HISTORY.has(product)
      const bars = frontSeries(rows, !commodity).map(b => ({ t: b.t, o: b.o, h: b.h, l: b.l, c: b.c, v: b.v, contract: b.contract }))
      const report = quality(intradayQuality, bars, commodity ? {
        frontRule: 'Nearest contract observed in each session. If the expiring contract traded that session, later bars of the next contract are omitted until the next session.'
      } : {})
      return { ...base, bars, rolls: rollsOf(bars), coverageStart: bars[0]?.t ?? null, quality: report, error: null }
    }
    const { bars, coverageStart, ...checks } = await barQuery<FrontBars>(root, 'front', product, run, undefined, signal)
    return { ...base, bars, rolls: rollsOf(bars), coverageStart, quality: quality(dailyQuality, bars, checks), error: null }
  } catch (err) {
    signal?.throwIfAborted()
    return { ...base, error: `Futures bars unavailable: ${err instanceof Error ? err.message : String(err)}` }
  }
}

// ── futures curve (/api/charts/futures-curve?product=CL) ─────────────────────────────────────────────────────────────
// Daily closes (as reported by IBKR) of every collected contract by delivery month, for the latest session
// and the sessions one week and one month earlier (the latest collected session on or before each date).

export interface CurveRow {
  session_date: string; delivery_month: string; contract_id: string | number
  expiration_date?: string; close: number | null; volume: number | null
}

export interface FuturesCurveResponse {
  product: string; name: string; unit: string
  months: string[]
  snapshots: Array<{ id: 'latest' | 'week' | 'month'; label: string; session: string; points: Array<{ month: string; close: number; volume: number | null }> }>
  notes: string[]
  error: string | null
}

const minusDays = (date: string, days: number) => new Date(Date.parse(`${date}T00:00:00Z`) - days * 86_400_000).toISOString().slice(0, 10)

export function curveSnapshots(rows: CurveRow[]): Pick<FuturesCurveResponse, 'months' | 'snapshots' | 'notes'> {
  const bySession = new Map<string, Map<string, { close: number; volume: number | null }>>()
  for (const r of rows) {
    if (r.close == null || !Number.isFinite(r.close)) continue
    const session = bySession.get(r.session_date) ?? new Map()
    session.set(r.delivery_month, { close: r.close, volume: r.volume })
    bySession.set(r.session_date, session)
  }
  const sessions = [...bySession.keys()].sort()
  const latest = sessions.at(-1)
  if (!latest) return { months: [], snapshots: [], notes: ['No contract bars collected.'] }
  const atOrBefore = (date: string) => [...sessions].reverse().find(s => s <= date)
  const picks: Array<[FuturesCurveResponse['snapshots'][number]['id'], string, string | undefined]> = [
    ['latest', 'Latest', latest], ['week', '1 week earlier', atOrBefore(minusDays(latest, 7))], ['month', '1 month earlier', atOrBefore(minusDays(latest, 30))],
  ]
  const snapshots = picks.flatMap(([id, label, session]) => {
    if (!session) return []
    const points = [...bySession.get(session)!].map(([month, p]) => ({
      month,
      close: p.close,
      volume: p.volume
    })).sort((a, b) => a.month.localeCompare(b.month))
    return [{ id, label: `${session} (${label.toLowerCase()})`, session, points }]
  })
  // Expiry keeps a known, still-trading front month on the axis even when its latest bar is missing.
  // Keep the older fallback for callers that supply only bar prices.
  const unexpired = rows.filter(row => row.expiration_date && isoDay(row.expiration_date) >= latest).map(row => row.delivery_month)
  const months = [...new Set(unexpired.length ? unexpired
    : snapshots.flatMap(s => s.points.map(p => p.month)).filter(m => m >= snapshots[0].points[0]?.month))].sort()
  const notes = ['Each point is the same-session close reported by IBKR for its dated contract. Daily close can be the exchange settlement.']
  const priced = new Set(snapshots[0].points.map(point => point.month))
  const missing = months.filter(month => !priced.has(month))
  if (missing.length) notes.push(`No close in the latest session for ${missing.length} displayed contract month(s).`)
  const prev = sessions.length > 1 ? bySession.get(sessions[sessions.length - 2])!.size : 0
  const now = bySession.get(latest)!.size
  if (prev > now) notes.push(`The latest session has bars for ${now} contracts (previous session ${prev}); months without a bar are gaps, not zero.`)
  return { months, snapshots, notes }
}

export async function loadFuturesCurve(root: string, product: string,
  run: PythonRunner = runChartBarsPython, signal?: AbortSignal): Promise<FuturesCurveResponse> {
  const base = { product, name: PRODUCTS[product] ?? product, unit: futuresUnit(product), months: [], snapshots: [], notes: [] }
  if (!Object.hasOwn(PRODUCTS, product)) return { ...base, error: `Unknown product ${product}` }
  try {
    const rows = await barRows<CurveRow>(root, 'curve', product, run, undefined, signal)
    return { ...base, ...curveSnapshots(rows), error: null }
  } catch (err) {
    signal?.throwIfAborted()
    return { ...base, error: `Futures curve unavailable: ${err instanceof Error ? err.message : String(err)}` }
  }
}


export type ContractCoverage = {
  con_id: number; contract_id: string; delivery_month: string; expiration_date: string
  bar_interval: BarInterval; first_bar: string; last_bar: string; bars: number
}

export function loadFuturesContracts(root: string, product: string, run: PythonRunner = runChartBarsPython, signal?: AbortSignal) {
  if (!Object.hasOwn(PRODUCTS, product)) throw new Error('Futures product not found')
  return barRows<ContractCoverage>(root, 'contracts', product, run, undefined, signal)
}
