import { readFile } from 'node:fs/promises'
import { createHash } from 'node:crypto'
import { resolve, sep } from 'node:path'
import Papa from 'papaparse'
import { readDatasetText } from '../storage/datasets.ts'
import { loadPortWatch, loadPortWatchSeries } from './portwatch.ts'
import { hormuzArea, type HormuzResponse, type NgaWarning, type PollFailure, type SourceState, type TransitRow } from '../../shared/lib/hormuz.ts'

// /api/hormuz for the Market Pulse Hormuz Supply Disruption section. Reads committed
// generations only: the existing PortWatch chokepoint series and the NGA warning ledger. No collection happens here.

const HORMUZ = 'chokepoint6'
const START = '2023-01-01'
const FIELDS = ['n_tanker', 'n_container', 'n_dry_bulk', 'n_general_cargo', 'n_roro', 'n_total', 'capacity_tanker',
  'n_tanker_7d', 'n_tanker_30d', 'n_total_7d', 'n_total_30d', 'capacity_tanker_7d', 'n_tanker_7d_yoy_pct'] as const
const GATED = [['ukmto', 'UKMTO'], ['jmic', 'JMIC'], ['marad', 'MARAD advisories']] as const

const message = (error: unknown) => error instanceof Error ? error.message : 'Unavailable'
const text = (value: unknown) => typeof value === 'string' ? value : ''

async function health(root: string, name: string): Promise<Record<string, unknown>> {
  try {
    return JSON.parse(await readFile(resolve(root, 'state', `${name}_health.json`), 'utf8'))
  } catch {
    return {}
  }
}

async function transits(root: string): Promise<HormuzResponse['transits']> {
  const empty: HormuzResponse['transits'] = { error: null, rows: [], firstDate: '', lastDate: '', provisionalDays: 14, freshnessDays: 14,
    sourceUpdatedAt: '', lastSuccessAt: '', attribution: '', disruption: null }
  try {
    const overview = await loadPortWatch(root)
    if (!overview.available) return { ...empty, error: overview.error }
    const series = await loadPortWatchSeries(root, 'chokepoints', HORMUZ)
    const rows = series.rows.filter(r => r.date >= START).map((r): TransitRow => ({
      date: r.date, observed: r.observed === true, provisional: r.provisional === true, revised: r.revision_status === 'revised',
      ...Object.fromEntries(FIELDS.map(f => [f, typeof r[f] === 'number' ? r[f] : null])) as Omit<TransitRow, 'date' | 'observed' | 'provisional' | 'revised'>
    }))
    // PortWatch's own curated event for this chokepoint; the newest still-open one if several exist.
    const event = overview.events
      .filter(e => e.event_type === 'OT' && String(e.monitored_chokepoints ?? '').split(/[;, ]+/).includes(HORMUZ))
      .sort((a, b) => String(b.from_at).localeCompare(String(a.from_at)))
      .sort((a, b) => Number(!!a.to_at) - Number(!!b.to_at))[0]
    const dataset = overview.datasets.chokepoints ?? {}
    return {
      ...empty,
      rows,
      firstDate: rows[0]?.date ?? '',
      lastDate: overview.dataset_dates.chokepoints.last_date,
      provisionalDays: overview.provisional_days,
      freshnessDays: overview.freshness_days,
      sourceUpdatedAt: text(dataset.source_updated_at),
      lastSuccessAt: text(dataset.last_success_at),
      attribution: overview.attribution,
      disruption: event ? {
        name: text(event.event_name) || text(event.title),
        from: text(event.from_at).slice(
          0,
          10
        ),
        to: text(event.to_at).slice(
          0,
          10
        ),
        description: text(event.description)
      } : null
    }
  } catch (error) { return { ...empty, error: message(error) } }
}

type Row = Record<string, string>
async function ngaTable(root: string, entry: { path: string; sha256: string } | undefined): Promise<Row[]> {
  if (!entry) throw new Error('NGA warnings have not been synchronized')
  const path = resolve(root, entry.path)
  if (!path.startsWith(resolve(root, 'data/clean/nga/versions') + sep)) throw new Error('Invalid NGA path')
  // Tabular editions are stored datasets (server/datasets.ts); manifests record the SHA-256 of the canonical CSV text.
  const content = await readDatasetText(root, path)
  if (createHash('sha256').update(content, 'utf8').digest('hex') !== entry.sha256) throw new Error('NGA integrity check failed')
  const parsed = Papa.parse<Row>(content, { header: true, skipEmptyLines: true, delimiter: ',' })
  if (parsed.errors.length) throw new Error('Invalid NGA CSV')
  return parsed.data
}

type PollState = 'checkedAt' | 'pollStatus' | 'lastSuccessAt' | 'stale' | 'failure' | 'failingSince'

function pollFailure(value: unknown): PollFailure | null {
  if (!value || typeof value !== 'object') return null
  const f = value as Record<string, unknown>
  return { kind: text(f.kind), http_status: typeof f.http_status === 'number' ? f.http_status : null, message: text(f.message),
    at: text(f.at), url: text(f.url), retry_after: text(f.retry_after) }
}

let ngaCache: { key: string; value: Omit<HormuzResponse['incidents'], PollState> } | null = null
async function incidents(root: string): Promise<HormuzResponse['incidents']> {
  const state = await health(root, 'nga')
  const pollStatus = text(state.poll_status) || 'unknown'
  // The NGA poll state is independent of PortWatch; a failed poll keeps the committed ledger and flags it stale.
  const base = {
    checkedAt: text(state.checked_at),
    pollStatus,
    lastSuccessAt: text(state.last_success_at),
    stale: pollStatus !== 'ok' || state.freshness_status === 'stale',
    failure: pollStatus === 'failed' ? pollFailure(state.last_failure) ?? {
      kind: 'collector_error',
      http_status: null,
      message: text(state.detail),
      at: text(state.checked_at),
      url: '',
      retry_after: ''
    } : null,
    failingSince: text(state.failing_since)
  }
  try {
    const manifest = JSON.parse(await readFile(
      resolve(
        root,
        'data/clean/nga/current.json'
      ),
      'utf8'
    )) as { files: Record<string, {
        path: string;
        sha256: string
      }> }
    const key = `${manifest.files.warnings?.sha256}:${manifest.files.revisions?.sha256}`
    if (ngaCache?.key !== key) {
      const [current, revisions] = await Promise.all([ngaTable(root, manifest.files.warnings), ngaTable(root, manifest.files.revisions)])
      const status = new Map(current.map(r => [r.record_id, r.effective_status]))
      // The ledger holds every retained revision; the newest revision of each record is its current wording.
      const latest = new Map<string, Row>()
      for (const r of revisions) latest.set(r.record_id, r)
      const warnings = [...latest.values()].filter(r => hormuzArea(r.geographic_area_text)).map((r): NgaWarning => {
        let coordinates: Array<[number, number]> = []
        try {
          const parsed: unknown = JSON.parse(r.geographic_coordinates_json || '[]')
          if (Array.isArray(parsed)) coordinates = parsed.filter((p): p is [number, number] => Array.isArray(p) && p.length >= 2 && p.every(Number.isFinite)).map(p => [
            p[0],
            p[1]
          ])
        } catch { /* positions stay empty */ }
        const known = status.get(r.record_id)
        return {
          record_id: r.record_id, warning_identifier: r.warning_identifier, published_at: r.published_at, area_text: r.geographic_area_text,
          category: r.warning_category, text: r.original_text, coordinates,
          status: known === 'active' || known === 'cancelled' ? known : r.cancelled_at ? 'cancelled' : 'unknown'
        }
      }).sort((a, b) => a.published_at.localeCompare(b.published_at))
      const retrieved = revisions.map(r => r.retrieved_at).filter(Boolean).sort()
      ngaCache = { key, value: { error: null, warnings, collectedFrom: retrieved[0] ?? null, latestPublication: warnings.at(-1)?.published_at ?? '' } }
    }
    return { ...ngaCache.value, ...base }
  } catch (error) {
    return {
      error: message(error).includes('ENOENT') ? 'NGA warnings unavailable' : message(error),
      warnings: [],
      collectedFrom: null,
      latestPublication: '',
      ...base
    }
  }
}

export async function loadHormuz(root: string): Promise<HormuzResponse> {
  const [t, i, gated] = await Promise.all([transits(root), incidents(root), Promise.all(GATED.map(async ([source, label]): Promise<SourceState> => {
    const h = await health(root, source)
    return {
      source,
      label,
      status: text(h.poll_status) || 'not collected',
      detail: text(h.detail),
      lastSuccess: text(h.last_success_at),
      checkedAt: text(h.checked_at)
    }
  }))])
  return { loadedAt: new Date().toISOString(), transits: t, incidents: i, gated }
}
