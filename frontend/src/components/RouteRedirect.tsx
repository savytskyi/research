import { Navigate, useLocation } from 'react-router-dom'
import { themeOverride } from '../lib/themePreference'

/** Carry the current preview to the destination of an automatic redirect. */
export function RouteRedirect({ to }: { to: string }) {
  const theme = themeOverride(useLocation().search)
  if (!theme) return <Navigate to={to} replace />
  const destination = new URL(to, window.location.origin)
  destination.searchParams.set('theme', theme)
  return <Navigate to={destination.pathname + destination.search + destination.hash} replace />
}
