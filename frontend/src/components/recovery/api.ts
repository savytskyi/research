import { adminFetch, adminJson, adminPost } from '../../lib/adminAccess.ts'
import { fetchJson, readJson } from '../../lib/http.ts'

const PATH = '/api/portability'

export const recoveryCall = <T>(action: string, params: Record<string, unknown> = {}) => adminPost<T>(PATH, { action, params })
export const loadOverview = <T>(sizes: boolean, signal?: AbortSignal) =>
  fetchJson<T>(`${PATH}${sizes ? '?sizes=1' : ''}`, { cache: 'no-store', signal })
export const uploadBackup = (file: File) => adminJson<{ path: string }>(`${PATH}/upload`, {
  method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: file,
})

export async function downloadBackup(name: string) {
  const response = await adminFetch(`${PATH}/download?name=${encodeURIComponent(name)}`)
  if (!response.ok) await readJson(response, 'The backup could not be downloaded')
  const url = URL.createObjectURL(await response.blob())
  Object.assign(document.createElement('a'), { href: url, download: name }).click()
  setTimeout(() => URL.revokeObjectURL(url), 60_000)
}

export const failure = (reason: unknown) => reason instanceof Error ? reason.message : String(reason)

export function size(bytes: number | null | undefined): string {
  if (bytes == null) return 'Unavailable'
  const [unit, label] = bytes >= 1e9 ? [1e9, 'GB'] : bytes >= 1e6 ? [1e6, 'MB'] : bytes >= 1e3 ? [1e3, 'KB'] : [1, 'B']
  return `${(bytes / Number(unit)).toLocaleString(undefined, { maximumFractionDigits: 1 })} ${label}`
}
