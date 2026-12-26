import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { isDeepStrictEqual } from 'node:util'

type Entry = {
  vintage: string
  file: string
  sha256?: string
  source_sha256?: string
  publication?: { available_at: string | null; retrieved_at_utc?: string | null }
}
type Supplement = { file: string; sha256: string }

type Index = {
  prepared_version: number
  latest: string | null
  failures: Array<{ vintage: string; error: string }>
  edition_conflicts?: Array<{ vintage: string; error: string; edition_conflict_at: string; resolved_at?: string }>
  vintages: Entry[]
  editions?: Entry[]
  opec_crude_seasonal?: unknown
  opec_plus_crude_seasonal?: unknown
  market_availability?: unknown
  market_supplements?: Record<string, Record<string, Supplement>>
  last_poll_at?: string
  last_successful_poll_at?: string
  latest_source_checked_at?: string
}

function evidenceTime(value: string | null | undefined) {
  if (!value || !/(Z|[+-]\d{2}:\d{2})$/.test(value)) return NaN
  const fraction = /\.(\d+)(?:Z|[+-]\d{2}:\d{2})$/.exec(value)?.[1] ?? ''
  return Date.parse(value) * 1000 + Number(fraction.padEnd(6, '0').slice(3, 6))
}

function availableBy(value: string | null | undefined, cutoff: number) {
  return evidenceTime(value) <= cutoff
}

function cutoffTime(asOf: string | null) {
  if (asOf === null) return Date.now() * 1000
  if (/^\d{4}-\d{2}-\d{2}$/.test(asOf)) return evidenceTime(`${asOf}T23:59:59.999999Z`)
  return evidenceTime(asOf)
}

// Match the shared STEO publication rules for existing and rebuilt indexes.
function latestAtBoundary(rows: Entry[], boundary: number) {
  const identity = (row: Entry) => row.source_sha256 ?? row.sha256
  const same = (a: Entry, b: Entry) => {
    const source = identity(a)
    return (source !== undefined && source === identity(b)) || isDeepStrictEqual(a, b)
  }
  const receipts = new Map<number, Entry>()
  for (const row of rows) {
    const at = evidenceTime(row.publication?.retrieved_at_utc)
    const receipt = at <= boundary ? at : -Infinity
    const existing = receipts.get(receipt)
    if (existing && (!same(existing, row) || existing.sha256 !== row.sha256)) return undefined
    receipts.set(receipt, row)
  }
  const unknown = receipts.get(-Infinity)
  if (unknown && [...receipts.values()].some(row => !same(unknown, row))) return undefined
  return receipts.get(Math.max(...receipts.keys()))
}

export async function loadSteo(root: string, vintage: string | null = null, asOf: string | null = null) {
  const cutoff = Math.min(cutoffTime(asOf), Date.now() * 1000)
  if (!Number.isFinite(cutoff)) throw new Error('STEO as_of must be an ISO date or timestamp with an offset')
  const directory = resolve(root, 'data/derived/steo')
  let index: Index
  try {
    index = JSON.parse(await readFile(resolve(directory, 'index.json'), 'utf8')) as Index
    if (index.prepared_version !== 4 || !Array.isArray(index.vintages)) throw new Error('Invalid index')
  } catch {
    throw new Error('STEO prepared data unavailable. Run python -m backend.collectors.steo.sync and inspect its health report.')
  }
  const supplements = index.market_supplements
  delete index.market_supplements
  const boundaries = new Map<string, { at: number; rows: Entry[] }>()
  for (const row of index.editions ?? index.vintages) {
    const at = evidenceTime(row.publication?.available_at)
    if (!(at <= cutoff)) continue
    const before = boundaries.get(row.vintage)
    if (!before || at > before.at) boundaries.set(row.vintage, { at, rows: [row] })
    else if (at === before.at) before.rows.push(row)
  }
  const latest = [...boundaries.keys()].sort().at(-1)
  const conflicts = (index.edition_conflicts ?? []).filter(row =>
    availableBy(row.edition_conflict_at, cutoff) && !availableBy(row.resolved_at, cutoff)
  ).map(({ vintage, error }) => ({ vintage, error }))
  const selected = new Map<string, Entry>()
  for (const [vintage, { at, rows }] of boundaries) {
    const row = latestAtBoundary(rows, at)
    if (row) selected.set(vintage, row)
    else conflicts.push({ vintage, error: `STEO ${vintage} has ambiguous editions at the same availability boundary` })
  }
  delete index.edition_conflicts
  const conflict = conflicts.find(row => row.vintage === (vintage ?? latest))
  if (vintage !== null && conflict) throw new Error(conflict.error)
  for (const row of conflicts) selected.delete(row.vintage)
  index.vintages = [...selected.values()].sort((a, b) => a.vintage.localeCompare(b.vintage))
  delete index.editions
  index.latest = conflict ? null : latest ?? null
  if (asOf !== null || conflicts.length) {
    delete index.opec_crude_seasonal
    delete index.opec_plus_crude_seasonal
    delete index.market_availability
  }
  if (vintage === null) {
    // A failed generation leaves the last committed index intact. Read current
    // health independently so that failures cannot disappear behind old data.
    try {
      const health = JSON.parse(await readFile(resolve(root, 'state/steo_health.json'), 'utf8')) as Pick<Index, 'last_poll_at' | 'last_successful_poll_at' | 'latest_source_checked_at' | 'failures'> & { poll_status?: string }
      for (const key of ['last_poll_at', 'last_successful_poll_at', 'latest_source_checked_at'] as const) {
        if (health[key] !== undefined) index[key] = health[key]
      }
      if (health.poll_status === 'failed' || health.poll_status === 'partial') index.failures = health.failures || index.failures
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') index.failures = [
        ...(index.failures || []),
        {
          vintage: 'health',
          error: 'STEO health report could not be read'
        }
      ]
    }
    for (const row of conflicts) {
      if (!index.failures?.some(failure => failure.vintage === row.vintage && failure.error === row.error)) {
        index.failures = [...index.failures ?? [], { vintage: row.vintage, error: row.error }]
      }
    }
    return index
  }
  const item = index.vintages.find(row => row.vintage === vintage)
  if (!item || !/^\d{4}-\d{2}-[a-f0-9]{20}\.json$/.test(item.file)) throw new Error('STEO vintage not found')
  const content = await readFile(resolve(directory, item.file))
  const checksum = createHash('sha256').update(content).digest('hex')
  if (!item.file.endsWith(`-${checksum.slice(
    0,
    20
  )}.json`) || (item.sha256 && checksum !== item.sha256)) throw new Error('STEO prepared vintage failed checksum validation')
  const page = JSON.parse(content.toString('utf8')) as {
    errors?: Array<{
      forecast: number
      reported_vintage?: string
      reported_available_at?: string
      reported_editions?: Array<[string, string, number | null]>
    }>
    previous_vintage?: string | null
    curves?: Record<string, Array<Record<string, unknown>>>
    spreads?: unknown[]
    market?: unknown
    market_availability?: unknown
  }
  if (page.previous_vintage && !selected.has(page.previous_vintage)) {
    page.previous_vintage = null
    for (const curve of Object.values(page.curves ?? {})) {
      for (const point of curve) {
        for (const field of ['previous', 'previous_status', 'revision', 'previous_volume', 'volume_revision']) {
          if (field in point) point[field] = null
        }
      }
    }
  }
  // Prepared ranges lack constituent identities. Withhold them if a
  // contributing issue could be unresolved at this cutoff.
  if (conflicts.some(row => row.vintage < vintage)) page.spreads = []
  if (page.errors) page.errors = page.errors.flatMap(({ reported_editions, ...row }) => {
    if (!reported_editions) {
      return availableBy(row.reported_available_at, cutoff) && !conflicts.some(conflict => conflict.vintage === row.reported_vintage) ? [row] : []
    }
    const selected = reported_editions.reverse().find(([, at]) => availableBy(at, cutoff))
    if (!selected) return []
    const [reported_vintage, reported_available_at, reported] = selected
    if (reported === null || conflicts.some(conflict => conflict.vintage === reported_vintage)) return []
    return [{ ...row, reported_vintage, reported_available_at, reported, error: row.forecast - reported }]
  })
  if (asOf !== null) {
    delete page.market
    delete page.market_availability
  } else if (supplements) {
    const market = resolve(root, 'data/clean/steo/market')
    page.market = Object.fromEntries(await Promise.all(
      Object.entries(supplements[vintage] ?? {}).map(async ([kind, ref]) => {
        if (!ref.file.startsWith(`${vintage}-`) || !/^\d{4}-\d{2}-[a-z_]+-[a-f0-9]{64}-[a-f0-9]{16}\.json$/.test(ref.file)) {
          throw new Error('Invalid STEO market supplement reference')
        }
        const body = await readFile(resolve(market, ref.file))
        if (createHash('sha256').update(body).digest('hex') !== ref.sha256) {
          throw new Error('STEO market supplement failed checksum validation')
        }
        return [kind, JSON.parse(body.toString('utf8'))]
      })
    ))
    page.market_availability = index.market_availability
  }
  return page
}
