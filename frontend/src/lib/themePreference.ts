import { storePreference } from './browserPreferences.ts'
import graphite from '../config/graphite.json' with { type: 'json' }

export const themes = graphite.themes
export type Theme = keyof typeof themes
const defaultTheme: Theme = 'yellow'
const themeKey = 'appearance.theme'
const densityKey = 'appearance.density'

export const densities = { compact: 'Compact', comfortable: 'Comfortable' } as const
export type Density = keyof typeof densities

function parseTheme(value: string | null): Theme | undefined {
  return value !== null && Object.hasOwn(themes, value) ? value as Theme : undefined
}

export function themeOverride(search: string): Theme | undefined {
  return parseTheme(new URLSearchParams(search).get('theme'))
}

function readPreference(key: string) {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function writePreference(key: string, value: string) {
  try {
    storePreference(key, value)
    return true
  } catch {
    return false
  }
}

export function savedTheme(): Theme {
  return parseTheme(readPreference(themeKey)) ?? defaultTheme
}

export function saveTheme(theme: Theme) {
  return writePreference(themeKey, theme)
}

export function savedDensity(): Density {
  return readPreference(densityKey) === 'comfortable' ? 'comfortable' : 'compact'
}

export function saveDensity(density: Density) {
  return writePreference(densityKey, density)
}

export function applyDensity(density: Density) {
  document.documentElement.dataset.density = density
}

export function applyTheme(theme: Theme) {
  document.documentElement.dataset.theme = theme
}
