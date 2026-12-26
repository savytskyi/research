import { api } from './api'
import { STRUCTURE_SERIES, type StructureInputs } from './wtiStructure'

type StructureLoad = { inputs: StructureInputs; errors: string[] }
export type StructureState = { data: StructureLoad | null; loading: boolean; error: string | null }

export async function loadStructure(signal?: AbortSignal): Promise<StructureLoad> {
  const keys = Object.keys(STRUCTURE_SERIES) as Array<keyof StructureInputs>
  const settled = await Promise.allSettled(keys.map(key => api.pricingSeries(STRUCTURE_SERIES[key], signal)))
  const errors: string[] = []
  const entries = settled.map((result, index) => {
    const key = keys[index]
    if (result.status === 'fulfilled') return [key, result.value] as const
    const reason: unknown = result.reason
    errors.push(`${STRUCTURE_SERIES[key]}: ${reason instanceof Error ? reason.message : 'could not be loaded'}`)
    return [key, null] as const
  })
  return { inputs: Object.fromEntries(entries) as StructureInputs, errors }
}
