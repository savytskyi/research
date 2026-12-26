import { energyDb } from './energyDb.ts'
import { NotPublishedError } from '../infra/notPublished.ts'

export const NATIONAL_STORAGE = 'us_working_gas_storage_weekly'

type StorageSeries = {
  id: string
  label: string
  code: string
  points: { date: string; value: number | null }[]
  status: string
  checked_at: string | null
  detail: string | null
}

export async function publishedGasStorage(root: string, dataset?: string, generation?: number, signal?: AbortSignal) {
  try {
    return await energyDb(root).request<{
      generation: number | null
      series: StorageSeries[]
      incomplete: string[]
    }>('gas_storage', { dataset, generation }, signal)
  } catch (error) {
    if (error instanceof NotPublishedError) return { generation: null, series: [], incomplete: [] }
    throw error
  }
}
