import assert from 'node:assert/strict'
import { test } from 'node:test'
import { migratePreferences } from '../src/lib/migratePreferences.ts'

function browserStorage(values: Record<string, string>) {
  const entries = new Map(Object.entries(values))
  const storage: Storage = {
    get length() { return entries.size },
    key: index => [...entries.keys()][index] ?? null,
    getItem: key => entries.get(key) ?? null,
    setItem: (key, value) => { entries.set(key, value) },
    removeItem: key => { entries.delete(key) },
    clear: () => { entries.clear() },
  }
  return { entries, storage }
}

test('migrates existing preferences once and preserves current or unrelated entries', () => {
  const { entries, storage } = browserStorage({
    'oil.nav': 'classic',
    'oil.charts.saved.v1': '[{"raw":"retained"}]',
    'oil.equities.symbol.v1': '"AAPL"',
    'equities.symbol.v1': '"MSFT"',
    'oil.equities.window.v1': '"1y"',
    'options-portfolio-source': 'live',
  })
  migratePreferences(storage)
  migratePreferences(storage)
  assert.deepEqual(Object.fromEntries(entries), {
    'navigation.mode': 'classic',
    'charts.saved.v1': '[{"raw":"retained"}]',
    'equities.symbol.v1': '"MSFT"',
    'equities.window.v1': '"1y"',
    'options-portfolio-source': 'live',
  })
})

test('leaves the old value available when storage blocks a migration write', () => {
  const { storage } = browserStorage({ 'oil.nav': 'classic' })
  storage.setItem = () => {
    throw new Error('Storage quota reached')
  }
  assert.throws(() => migratePreferences(storage), /quota/)
  assert.equal(storage.getItem('oil.nav'), 'classic')
})
