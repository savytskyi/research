import type { InfrastructureStatus, PhysicalRow } from '../../shared/types/physical.ts'

// Official and satellite files are revision ledgers, not current-only tables.
export function latestRevisions<T extends Record<string, unknown>>(rows: T[]): T[] {
  const latest = new Map<string, T>()
  const captured = (row: T) => Math.max(...['available_at', 'retrieved_at', 'downloaded_at'].map(key => Date.parse(String(row[key] || '')) || 0))
  for (const [index, row] of rows.entries()) {
    const id = String(row.record_id || row.revision_id || index)
    const prior = latest.get(id)
    if (!prior || captured(row) >= captured(prior)) latest.set(id, row)
  }
  return [...latest.values()]
}

export function currentClaims(claims: PhysicalRow[], articles: Record<string, unknown>[]) {
  const active = new Set(latestRevisions(articles).map(row => row.revision_id))
  return claims.filter(row => active.has(row.publication_revision_id))
}

export function decodeInference(row: PhysicalRow): InfrastructureStatus {
  const decoded: Record<string, unknown> = { ...row }
  for (const key of [
    'official_signal',
    'port_signal',
    'tanker_signal',
    'satellite_signal',
    'rule_parameters',
    'supporting_evidence',
    'conflicting_evidence',
    'evidence_revision_ids_json',
    'rules_triggered'
  ]) decoded[key] = JSON.parse(row[key])
  for (const key of ['supporting_evidence', 'conflicting_evidence', 'evidence_revision_ids_json', 'rules_triggered']) {
    const value = decoded[key]
    if (!Array.isArray(value) || !value.every(item => typeof item === 'string')) throw new Error(`Invalid inference array: ${key}`)
  }
  for (const key of ['official_signal', 'port_signal', 'tanker_signal', 'satellite_signal', 'rule_parameters']) {
    const value = decoded[key]
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`Invalid inference object: ${key}`)
  }
  for (const key of ['official_signal', 'port_signal', 'tanker_signal', 'satellite_signal']) {
    const signal = decoded[key] as Record<string, unknown>
    if (signal.evidence !== undefined && (!Array.isArray(signal.evidence) || !signal.evidence.every(item => typeof item === 'string'))) throw new Error(`Invalid inference evidence: ${key}`)
    for (const field of ['state', 'reason', 'latest_date']) {
      if (signal[field] !== undefined && typeof signal[field] !== 'string') throw new Error(`Invalid inference signal field: ${key}.${field}`)
    }
  }
  const parameters = decoded.rule_parameters as Record<string, unknown>
  for (const key of ['freshness_days', 'official_freshness_days']) {
    const value = parameters[key]
    if (typeof value !== 'number' || !Number.isInteger(value) || value < 1) throw new Error(`Invalid inference threshold: ${key}`)
  }
  for (const key of ['asset', 'asset_id', 'as_of_at', 'rule_version', 'official_status', 'inferred_status', 'confidence', 'confidence_reason']) {
    if (typeof row[key] !== 'string' || !row[key]) throw new Error(`Missing inference field: ${key}`)
  }
  if (!Number.isFinite(Date.parse(row.as_of_at))) throw new Error('Invalid inference timestamp')
  if (!['true', 'false'].includes(row.disagreement?.toLowerCase())) throw new Error('Invalid inference disagreement flag')
  decoded.disagreement = row.disagreement.toLowerCase() === 'true'
  return decoded as InfrastructureStatus
}

// Identify incompatible attributed statements, never an inferred physical status.
// Date-only publications overlap the entire UTC day; distinct instant timestamps
// have a known order. Unknown asset or publication time cannot form a conflict.
export function noticeConflicts(rows: PhysicalRow[]) {
  const interval = (row: PhysicalRow): [number, number] | null => {
    if (row.published_at) {
      const at = Date.parse(row.published_at)
      return Number.isFinite(at) ? [at, at] : null
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(row.publication_date || '')) return null
    const start = Date.parse(row.publication_date)
    return Number.isFinite(start) && new Date(start).toISOString().slice(0, 10) === row.publication_date ? [start, start + 86400000 - 1] : null
  }
  const statements = rows.filter(row => row.source_class === 'official_statement' && row.asset_id && row.revision_id && (
    row.claim_type === 'status_statement' && ['shut', 'operating', 'operating_reduced'].includes(row.claimed_status)
    || row.claim_type === 'force_majeure_statement' && ['force_majeure_declared', 'force_majeure_lifted'].includes(row.claimed_status)))
  const conflicts: { assetId: string; dimension: string; revisionIds: string[] }[] = []
  for (let i = 0; i < statements.length; i++) {
    const a = statements[i]
    const left = interval(a)
    if (!left) continue
    for (const b of statements.slice(i + 1)) {
      if (a.asset_id !== b.asset_id || a.claim_type !== b.claim_type || a.claimed_status === b.claimed_status) continue
      const right = interval(b)
      if (right && Math.max(left[0], right[0]) <= Math.min(left[1], right[1])) {
        conflicts.push({ assetId: a.asset_id, dimension: a.claim_type, revisionIds: [a.revision_id, b.revision_id] })
      }
    }
  }
  return conflicts
}
