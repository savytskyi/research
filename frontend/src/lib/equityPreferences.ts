import { readPreference, usePreference } from './preferences.ts'

export type EquityWatchlist = { name: string; instruments: string[] }

export function readEquityPreference<T>(name: string, initial: T) {
  return readPreference(`equities.${name}.v1`, initial)
}

export function useEquityPreferences<T>(name: string, initial: T) {
  return usePreference(`equities.${name}.v1`, initial)
}
