import type { PhysicalRow } from '../../shared/types/physical'
import type { Feature, FeatureCollection, Geometry, NgaAsset, NgaProximity, NgaWindow, Position } from '../../shared/types/nga'
export type { Feature, FeatureCollection, Geometry, NgaAsset, NgaProximity, NgaWindow, Position }

let basemapPromise: Promise<FeatureCollection> | null = null

/** Load and cache the static NGA coastline basemap once per session. */
export function loadNgaBasemap(baseUrl?: string): Promise<FeatureCollection> {
  const base = baseUrl ?? (import.meta as { env?: { BASE_URL?: string } }).env?.BASE_URL ?? '/'
  if (!basemapPromise) {
    basemapPromise = fetch(`${base}maps/nga-land.json`)
      .then(response => {
        if (!response.ok) throw new Error('Basemap unavailable')
        return response.json()
      })
      .then(value => featureCollection(value))
      .catch(error => {
        basemapPromise = null
        throw error
      })
  }
  return basemapPromise
}
function position(value: unknown): value is Position {
  return Array.isArray(value) && value.length===2 && value.every(v=>typeof v==='number' && Number.isFinite(v)) && Math.abs(value[0])<=540 && Math.abs(value[1])<=90
}
export function validGeometry(value: unknown): value is Geometry {
  if (!value || typeof value!=='object' || !('type' in value) || !('coordinates' in value)) return false
  const {type,coordinates}=value
  const positions=(v: unknown) => Array.isArray(v) && v.length>0 && v.length<=20_000 && v.every(position)
  const rings=(v: unknown) => Array.isArray(v) && v.length>0 && v.every(positions)
  if (type==='Point') return position(coordinates)
  if (type==='MultiPoint' || type==='LineString') return positions(coordinates)
  if (type==='Polygon' || type==='MultiLineString') return rings(coordinates)
  if (type==='MultiPolygon') return Array.isArray(coordinates) && coordinates.length>0 && coordinates.every(rings)
  return false
}
export function featureCollection(value: unknown): FeatureCollection {
  if (!value || typeof value!=='object' || !('features' in value) || !Array.isArray(value.features)) return {type:'FeatureCollection',features:[]}
  return {
    type:'FeatureCollection',
    features:value.features.filter((f):f is Feature=>!!f && typeof f==='object' && validGeometry(f.geometry) && !!f.properties && typeof f.properties==='object')
  }
}
export function ngaGeometry(row: PhysicalRow): FeatureCollection {
  try {
    return featureCollection(JSON.parse(row.warning_geometry_json))
  } catch {
    return {type:'FeatureCollection',features:[]}
  }
}
export function allPositions(geometry: Geometry): Position[] {
  if (geometry.type==='Point') return [geometry.coordinates]
  if (geometry.type==='MultiPoint' || geometry.type==='LineString') return geometry.coordinates
  if (geometry.type==='MultiPolygon') return geometry.coordinates.flat(2)
  return geometry.coordinates.flat()
}
export function geometryPath(geometry: Geometry): string {
  const line=(points: Position[],close=false)=>points.map(([x,y],i)=>`${i?'L':'M'}${x.toFixed(5)},${(-y).toFixed(5)}`).join(' ')+(close?' Z':'')
  if (geometry.type==='Point' || geometry.type==='MultiPoint') return ''
  if (geometry.type==='LineString') return line(geometry.coordinates)
  if (geometry.type==='MultiLineString') return geometry.coordinates.map(r=>line(r)).join(' ')
  if (geometry.type==='MultiPolygon') return geometry.coordinates.flat().map(r=>line(r,true)).join(' ')
  return geometry.coordinates.map(r=>line(r,true)).join(' ')
}
export function ngaProximity(row: PhysicalRow): NgaProximity[] {
  try {
    const values: unknown=JSON.parse(row.infrastructure_matches_json)
    return Array.isArray(values)?values.filter((v):v is NgaProximity=>!!v && typeof v.id==='string' && typeof v.name==='string' && typeof v.distance_nm==='number' && Number.isFinite(v.distance_nm) && Array.isArray(v.references)):[]
  } catch {return []}
}
export function ngaWindows(row: PhysicalRow): NgaWindow[] {
  try {
    const values: unknown=JSON.parse(row.validity_windows_json)
    return Array.isArray(values)?values.filter((v):v is NgaWindow=>!!v && typeof v.from_at==='string' && typeof v.to_at==='string' && typeof v.raw_text==='string' && !!v.recurrence && typeof v.recurrence==='object'):[]
  } catch {return []}
}
