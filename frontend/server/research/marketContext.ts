import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { MarketContextData } from '../../shared/types/marketContext.ts'

const views = ['consumption', 'aviation', 'weather', 'macro']
const day = 86400000
const validDate = (value: unknown) => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(
  0,
  10
) === value
const nullableNumber = (value: unknown) => value === null || (typeof value === 'number' && Number.isFinite(value))

export function validateContext(data: MarketContextData) {
  if (data.schema_version !== 1 || !Array.isArray(data.series) || !Array.isArray(data.outlooks) || !Array.isArray(data.revisions) || typeof data.methodology !== 'string') throw new Error('Invalid context schema')
  for (const s of data.series) {
    if (!s || typeof s.id !== 'string' || typeof s.title !== 'string' || typeof s.kind !== 'string' || typeof s.unit !== 'string' || typeof s.source !== 'string' || ![
      'daily',
      'monthly'
    ].includes(s.frequency) || !Array.isArray(s.views) || !s.views.every(v => views.includes(v)) || !Array.isArray(s.points) || !Number.isFinite(s.stale_after_days)) throw new Error('Invalid context series')
    for (const p of [...s.points,...(s.weekly_points || []),...(s.latest ? [s.latest] : [])]) {
      if (!p || !validDate(p.date) || !nullableNumber(p.value)) throw new Error('Invalid context observation')
    }
  }
  for (const o of data.outlooks) {
    if (!o || ![
      '6-10',
      '8-14'
    ].includes(o.horizon) || typeof o.status !== 'string' || (o.categories && (!Array.isArray(o.categories) || !o.categories.every(c => [
      'Above',
      'Below',
      'Near'
    ].includes(c.category) && Number.isFinite(c.minimum_probability) && Number.isFinite(c.maximum_probability) && c.minimum_probability >= 0 && c.maximum_probability <= 100 && c.minimum_probability <= c.maximum_probability)))) throw new Error('Invalid context outlook')
  }
  for (const r of data.revisions) if (!r || ![
    r.title,
    r.source,
    r.unit,
    r.period,
    r.kind,
    r.first_seen_at
  ].every(v=>typeof v === 'string')) throw new Error('Invalid context revision')
  if (data.industrial_comparison && (!Array.isArray(data.industrial_comparison) || !data.industrial_comparison.every(p => validDate(p.date) && nullableNumber(p.industrial) && nullableNumber(p.vehicle_miles)))) throw new Error('Invalid industrial comparison')
}

export function selectContext(data: MarketContextData, view: string, country: string | null) {
  if (!views.includes(view)) throw new Error('Unknown context view')
  const code = country?.toUpperCase()
  const us = !code || ['US', 'USA'].includes(code)
  return {
    ...data,
    series: us ? data.series.filter(s => s.views.includes(view)) : [],
    industrial_comparison: us && ['macro','consumption'].includes(view) ? data.industrial_comparison : [],
    outlooks: view === 'weather' && us ? data.outlooks : [],
    revisions: data.revisions.filter(r => (!code || r.country === code || (code === 'USA' && r.country === 'US')) && (view === 'weather' ? r.commodity === 'weather' : view === 'macro' ? ['Federal Reserve Board', 'New York Fed', 'Savytskyi Research', 'U.S. Bureau of Labor Statistics', 'U.S. Bureau of Economic Analysis', 'U.S. Census Bureau', 'U.S. Department of Labor'].includes(r.source) : view === 'aviation' ? r.metric === 'flights' || r.source === 'TSA' || r.source === 'BTS' : r.source === 'TSA' || [
      'product_supplied',
      'consumption',
      'transport_activity'
    ].includes(r.metric))).slice(
      0,
      30
    )
  }
}

async function optionalJson(path: string) {
  try {
    return JSON.parse(await readFile(path, 'utf8'))
  }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw error
  }
}

type Health = { status?: string; detail?: string; checked_at?: string; last_success_at?: string; new_observations?: number; revised_observations?: number }
type Manifest = { status?: string; started_at?: string; sources?: Record<string, Health> }
function currentHealth(manifest: Manifest | null, name: string): Health | undefined {
  const item = manifest?.sources?.[name]
  return item || (manifest?.status === 'running' ? { status:'running',checked_at:manifest.started_at,detail:'Synchronization is incomplete.' } : undefined)
}

type PricingHealth = { status?: string; startedAt?: string; lastCollection?: { finishedAt?: string; failures?: Array<{ series?: string; error?: string }> } }
function spotHealth(pricing: PricingHealth | null, dataset: string): Health | undefined {
  if (!pricing) return undefined
  if (pricing.status === 'running') return { status:'running',checked_at:pricing.startedAt,detail:'Pricing synchronization is incomplete.' }
  const failure = pricing.lastCollection?.failures?.find(f=>f.series === dataset)
  return { status:failure ? 'error' : 'ok',checked_at:pricing.lastCollection?.finishedAt,detail:failure?.error }
}

export async function marketContext(root: string, view: string, country: string | null) {
  const [prepared, local, countries, pricing] = await Promise.all([
    optionalJson(resolve(root,'data/clean/market_context/prepared.json')),
    optionalJson(resolve(root,'state/market_context_health.json')),
    optionalJson(resolve(root,'config/countries.json')),
    optionalJson(resolve(root,'state/pricing_health.json')),
  ])
  const data: MarketContextData = prepared || { schema_version:1,prepared_at:null,series:[],outlooks:[],revisions:[],methodology:'' }
  validateContext(data)
  const code = country?.toUpperCase()
  const canonical = countries?.countries?.find((c: {iso2: string; iso3: string}) => c.iso2 === code || c.iso3 === code)?.iso2 || code || null
  const selected = selectContext(data,view,canonical)
  const now = Date.now()
  selected.series = selected.series.map(s => {
    if (s.source === 'FRED') return { ...s, latest: null, points: [], stale: true, check_stale: true, status: 'retired',
      detail: 'FRED collection has ended. A permitted current source is unavailable.' }
    const latest = currentHealth(local,s.id)
    if (latest?.checked_at && latest.checked_at >= (s.checked_at || '')) s = {...s,...latest}
    if (s.id === 'oil_gas_relative_price') {
      const dependencies = ['pricing_wti_spot', 'pricing_henry_hub_spot'].map(dataset => spotHealth(pricing, dataset))
      if (dependencies.some(h=>h && h.status !== 'ok')) s = {
        ...s,
        status:'error',
        detail:'WTI or Henry Hub refresh failed or is incomplete; retained observations are shown.'
      }
    }
    const period = s.latest?.date || ''
    const [year, month] = period.split('-').map(Number)
    const end = s.frequency === 'monthly' && period ? Date.UTC(year,month,0) : Date.parse(period)
    const age = Math.floor(now/day)-Math.floor(end/day)
    const checked = Date.parse(s.checked_at || '')
    return { ...s, stale: !Number.isFinite(age) || age < 0 || age > s.stale_after_days,
      check_stale: !Number.isFinite(checked) || checked > now || now-checked>7*day }
  })
  selected.outlooks = selected.outlooks.map(o => {
    const latest = currentHealth(local,o.horizon)
    if (latest?.checked_at && latest.checked_at >= (o.checked_at || '')) o = {...o,...latest}
    const checked = Date.parse(o.checked_at || '')
    const issued = Date.parse(o.publication_date || '')
    return {
      ...o,
      stale: !validDate(o.valid_end) || now >= Date.parse(o.valid_end!) + day || !Number.isFinite(checked) || checked > now || now-checked > 2*day || !validDate(o.publication_date) || now-issued > 3*day
    }
  })
  return selected
}
