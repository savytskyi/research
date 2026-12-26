import { storePreference } from './browserPreferences.ts'
import { useState } from 'react'

export function readPreference<T>(key: string, initial: T): T {
  try {
    const parsed = JSON.parse(localStorage.getItem(key) ?? 'null')
    return parsed ?? initial
  } catch { return initial }
}

export function usePreference<T>(key: string, initial: T) {
  const [prevKey, setPrevKey] = useState(key)
  const [value, setValue] = useState<T>(() => readPreference(key, initial))
  const [error, setError] = useState<string | null>(null)
  if (prevKey !== key) {
    setPrevKey(key)
    setValue(readPreference(key, initial))
    setError(null)
  }

  function save(next: T) {
    setValue(next)
    try {
      storePreference(key, JSON.stringify(next))
      setError(null)
    } catch {
      setError('Browser storage is unavailable. Changes last until you leave this page.')
    }
  }

  return { value, save, error }
}
