import { type ReactNode } from 'react'
import { usePreference } from '../../lib/preferences.ts'
import { DepthPreferencesContext } from './useDepthPreferences'
import type { Preferences } from './depthSelection'

export function DepthPreferences({ children }: { children: ReactNode }) {
  const { value, save, error } = usePreference<Preferences>('market-depth.selection.v1', {})
  return <DepthPreferencesContext value={{ value, save, error }}>{children}</DepthPreferencesContext>
}
