/** Shows what the recovery copy policy would remove. Changes nothing and can run beside the dashboard.
 *
 *    node --experimental-strip-types frontend/scripts/pluginCopies.ts [--verify] [plugin storage]
 *
 *  Copies without a manifest are kept. --verify reads them in full and shows the result as if they had been verified. */
import { readFileSync, realpathSync } from 'node:fs'
import { resolve } from 'node:path'
import { parseArgs } from 'node:util'
import { setting } from '../server/infra/env.ts'
import { copiesToKeep, inspectWith, tidyCopies } from '../server/plugins/copies.ts'
import { PluginRuntime } from '../server/plugins/runtime.ts'

const checkout = resolve(import.meta.dirname, '../..')
const { values, positionals } = parseArgs({ options: { verify: { type: 'boolean' } }, allowPositionals: true })
const root = realpathSync(positionals[0] ?? (setting(checkout, 'SR_PLUGIN_ROOT') || PluginRuntime.defaultRoot()))
const installed = JSON.parse(readFileSync(resolve(root, 'registry.json'), 'utf8')) as Record<string, { generation?: string; retired?: string[] }>
const keep = copiesToKeep(checkout)
for (const [id, { generation, retired = [] }] of Object.entries(installed)) {
  const report = await tidyCopies({ root, id, active: generation, retired, keep, inspect: inspectWith(checkout), verifyOld: values.verify, dryRun: true })
  console.log(JSON.stringify({ id, active: generation, keep, ...report }, null, 2))
}
