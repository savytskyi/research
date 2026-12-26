import releaseDates from '../../../config/cftc_bank_participation.json' with { type: 'json' }
import Papa from 'papaparse'
import type {
  BankExposure, BankGroup, BankInstrument, BankParticipation, BankReport, BankReportKind
} from '../../shared/types/bankParticipation.ts'
import { readDatasetTexts } from '../storage/datasets.ts'

const releaseSchedule: Record<string, string> = releaseDates
const groups = ['us', 'non_us', 'total'] as const
const kinds = ['futures', 'gross_options'] as const
const fields = {
  futures: ['long', 'short', 'open_interest'],
  calls: ['long_calls', 'short_calls', 'call_open_interest'],
  puts: ['long_puts', 'short_puts', 'put_open_interest'],
} as const
const instruments = { futures: ['futures'], gross_options: ['calls', 'puts'] } as const
type Row = Record<string, string>

function number(raw?: string): number | null {
  const value = raw?.trim()
  return value && /^\d+(?:\.\d+)?$/.test(value) && Number.isFinite(Number(value)) ? Number(value) : null
}

function exposure(row: Row, instrument: BankInstrument, oi: number | null): BankExposure {
  const [longField, shortField] = fields[instrument]
  const long = number(row[longField])
  const short = number(row[shortField])
  const net = long != null && short != null ? long - short : null
  const share = (value: number | null, field: string) => value == null ? null
    : oi != null && oi > 0 ? 100 * value / oi : number(row[`${field}_percent`])
  return {
    long, short, net,
    longShare: share(long, longField), shortShare: share(short, shortField),
    netShare: net != null && oi != null && oi > 0 ? 100 * net / oi : null,
  }
}

function time(value?: string) {
  const stamp = Date.parse(value ?? '')
  return Number.isFinite(stamp) ? stamp : -Infinity
}

function reports(csv: string | null, kind: BankReportKind, market: 'GC' | 'SI'): BankReport[] {
  if (csv == null) return []
  const parsed = Papa.parse<Row>(csv, { header: true, skipEmptyLines: 'greedy' })
  if (parsed.errors.length) throw new Error('Stored Bank Participation report has invalid rows')
  const history = new Map<string, Map<string, Map<string, Row>>>()
  for (const row of parsed.data) {
    if (row.market !== market || !groups.includes(row.bank_group as BankGroup)) continue
    const date = row.observation_date
    const editions = history.get(date) ?? new Map<string, Map<string, Row>>()
    const edition = row.sha256 || row.first_seen_at || ''
    const rows = editions.get(edition) ?? new Map<string, Row>()
    rows.set(row.bank_group, row)
    editions.set(edition, rows)
    history.set(date, editions)
  }

  return [...history].sort(([a], [b]) => a.localeCompare(b)).map(([date, editions]) => {
    // All values for an observation, including the shared market OI, come from one edition.
    const [rows] = [...editions.values()].sort((a, b) =>
      time(b.values().next().value?.first_seen_at) - time(a.values().next().value?.first_seen_at))
    const edition = rows.values().next().value
    const sourceUrl = edition?.source_url
    const openInterest = Object.fromEntries(instruments[kind].map(instrument => [
      instrument, number(rows.get('us')?.[fields[instrument][2]]),
    ]))
    return {
      date, scheduledPublication: releaseSchedule[date] ?? null,
      firstSeen: edition?.first_seen_at || null,
      sourceUrl: sourceUrl && /^https:\/\/www\.cftc\.gov\/MarketReports\/BankParticipation\/dea[a-z]{3}\d{2}[fo]$/i.test(sourceUrl)
        ? sourceUrl : null,
      openInterest,
      groups: Object.fromEntries(groups.flatMap(group => {
        const row = rows.get(group)
        return row ? [[group, Object.fromEntries(instruments[kind].map(instrument =>
          [instrument, exposure(row, instrument, openInterest[instrument])]))]] : []
      })),
    }
  })
}

export async function loadBankParticipation(root: string, market: 'GC' | 'SI'): Promise<BankParticipation> {
  const paths = kinds.map(kind => `data/clean/cftc/bank_participation_${kind}.csv`)
  const files = await readDatasetTexts(root, paths)
  return {
    futures: reports(files[paths[0]], 'futures', market),
    gross_options: reports(files[paths[1]], 'gross_options', market),
  }
}
