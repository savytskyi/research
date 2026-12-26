import { createContext, useContext } from 'react'
import { depthTimeZones, type Preferences } from './depthSelection'

export const DepthPreferencesContext = createContext<{
  value: Preferences
  save: (value: Preferences) => void
  error: string | null
}>({ value: {}, save: () => {}, error: null })

export function useDepthPreferences() {
  return useContext(DepthPreferencesContext)
}

export function useDepthTimeZone() {
  const { value } = useDepthPreferences()
  const zone = value.timeZone
  return zone === 'local' ? Intl.DateTimeFormat().resolvedOptions().timeZone :
    zone && depthTimeZones.includes(zone) ? zone : 'UTC'
}
