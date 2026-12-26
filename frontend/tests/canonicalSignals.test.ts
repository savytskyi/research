import test from 'node:test'
import assert from 'node:assert/strict'
import { readdir, readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import type { SeriesDefinition } from '../shared/config/seriesMetadata.ts'
import { loadComponent } from './loadComponent.ts'

const SRC = fileURLToPath(new URL('../src/', import.meta.url))

async function sources(dir = SRC): Promise<string[]> {
  const files: string[] = []
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) files.push(...await sources(path))
    else if (/\.tsx?$/.test(entry.name)) files.push(path)
  }
  return files
}

test('a series description states movement and never a market direction', async t => {
  const { describeSeries } = await loadComponent<typeof import('../src/lib/signals')>(t, '/src/lib/signals.ts')
  const definition = { shortName: 'Crude stocks', unit: 'thousand barrels', supportsSeasonality: true } as SeriesDefinition
  for (const [last, movement] of [[120, 'rising'], [80, 'falling'], [100, 'unchanged']] as const) {
    const description = describeSeries([{ date: '2026-11-06', value: 100 }, { date: '2026-11-13', value: last }], definition)
    assert.equal(description.movement, movement)
    assert.doesNotMatch(JSON.stringify(description), /bullish|bearish/i)
  }
})

/** bullish/bearish directions come from the saved assessment (assessment/, /api/oil-market/labels). Frontend
 * code may display or colour them, but must not derive one from data with a conditional. The rule covers every module,
 * so the test reads their source. */
test('no frontend module derives its own bullish/bearish direction', async () => {
  // An assignment (`:` or `=`, not a `===` comparison) whose value is a conditional yielding the label.
  const assignment = /\b(?:direction|signal|label)\s*(?::|=(?!=))\s*[^\n]*\?\s*['"](?:bullish|bearish)['"]/i
  const offenders = []
  for (const file of await sources()) {
    if (assignment.test(await readFile(file, 'utf8'))) offenders.push(file.slice(SRC.length))
  }
  assert.deepEqual(offenders, [])
})
