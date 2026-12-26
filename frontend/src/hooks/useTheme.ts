import { createContext, useContext } from 'react'
import type { Density, Theme } from '../lib/themePreference'

export const ThemeContext = createContext<{
  theme: Theme
  selectTheme: (theme: Theme) => void
  density: Density
  selectDensity: (density: Density) => void
  storageFailed: boolean
} | null>(null)

export function useTheme() {
  const appearance = useContext(ThemeContext)
  if (!appearance) throw new Error('Appearance requires a theme provider')
  return appearance
}
