import type { PhysicalRow } from '../../shared/types/physical'
export type NgaRegion = { id: string; name: string; basis: string[]; oil_context: string[] }
export function ngaRegions(row: PhysicalRow): NgaRegion[] {
  try {
    const data: unknown = JSON.parse(row.region_matches_json)
    return Array.isArray(data) ? data.filter((r): r is NgaRegion => !!r && typeof r.id === 'string' && typeof r.name === 'string' && Array.isArray(r.basis) && r.basis.every((v: unknown) => typeof v === 'string') && Array.isArray(r.oil_context) && r.oil_context.every((v: unknown) => typeof v === 'string')) : []
  } catch { return [] }
}
export function ngaPoints(row: PhysicalRow): [number, number][] {
  try {
    const data: unknown = JSON.parse(row.geographic_coordinates_json)
    return Array.isArray(data) ? data.filter((p): p is [number, number] => Array.isArray(p) && p.length === 2 && p.every(v => typeof v === 'number' && Number.isFinite(v)) && Math.abs(p[0]) <= 180 && Math.abs(p[1]) <= 90) : []
  } catch { return [] }
}
export function ngaStatus(row: PhysicalRow, now: number) {
  const expiry = row.warning_expires_at ?? (row.validity_basis?.startsWith('explicit_self_cancellation_time') ? row.valid_until : '')
  if (row.effective_status === 'active' && expiry && Date.parse(expiry) <= now) return 'expired_by_explicit_time'
  return row.effective_status || 'historical_revision'
}

export function ngaDatasetUrl(row: PhysicalRow) {
  try {
    const receipt: unknown = JSON.parse(row.raw_receipt_json)
    if (receipt && typeof receipt === 'object' && 'source_url' in receipt && typeof receipt.source_url === 'string') return receipt.source_url
  } catch { /* Original provenance remains unavailable for malformed metadata. */ }
  return row.source_url
}
