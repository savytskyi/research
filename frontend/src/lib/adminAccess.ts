/** Requests that need the administrator password. The server decides which do; a 401 asks for it and repeats the request once. */
import { fetchApi, readJson } from './http.ts'

export const ADMIN_PATH = '/api/admin/session'
let ask: (() => Promise<boolean>) | undefined

/** Registered by the sign-in dialog. The promise resolves to false when the user cancels. */
export function setAdminPrompt(prompt: typeof ask) {
  ask = prompt
}

export async function adminFetch(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetchApi(path, init)
  if (response.status !== 401 || !ask || !await ask()) return response
  return fetchApi(path, init)
}

export async function adminJson<T>(path: string, init?: RequestInit): Promise<T> {
  return readJson<T>(await adminFetch(path, init), status => `Request failed: ${status}`, init?.signal)
}

export const adminPost = <T>(path: string, body: unknown) => adminJson<T>(path, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})
