const legacyKeys = new Map([
  ['oil.nav', 'navigation.mode'],
  ['oil.charts.saved.v1', 'charts.saved.v1'],
])

// Browser storage is scoped to the origin, so this also works when only the URL path changes.
export function migratePreferences(storage: Storage) {
  for (let index = storage.length - 1; index >= 0; index--) {
    const oldKey = storage.key(index)
    if (!oldKey) continue
    const newKey = legacyKeys.get(oldKey) ??
      (oldKey.startsWith('oil.equities.') && oldKey.endsWith('.v1') ? oldKey.slice(4) : undefined)
    if (!newKey) continue

    const value = storage.getItem(oldKey)
    if (value !== null && storage.getItem(newKey) === null) storage.setItem(newKey, value)
    storage.removeItem(oldKey)
  }
}
