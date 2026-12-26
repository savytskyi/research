// The app is served under Vite's `base`, while
// API calls, public files and plain links are written root-absolute ('/api/...').
const prefix = (import.meta.env?.BASE_URL ?? '/').replace(/\/$/, '')

export function withBase(path: string) {
  if (!prefix || !path.startsWith('/') || path.startsWith('//')) return path
  return path === prefix || path.startsWith(`${prefix}/`) ? path : prefix + path
}
