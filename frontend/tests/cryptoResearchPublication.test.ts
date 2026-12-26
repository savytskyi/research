import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtemp, rm } from 'node:fs/promises'
import { createServer as createHttpServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { createServer } from 'vite'
import { checkoutRoot } from '../server/checkoutRoot.ts'
import { python } from '../server/infra/pythonCli.ts'

const fixture = `
import json
import sys
from datetime import date

from backend.common.common import ROOT
from backend.markets.crypto.research_providers import coin_metrics, gecko, stable_history
from backend.markets.crypto.research_store import Batch

section = sys.argv[1]
levels = json.loads(sys.argv[2])
today = date(2026, 6, 1)

class Client:
    def coin_catalog(self):
        return {"SplyCur": {"btc"}}

    def get(self, host, path, params):
        if section == "network":
            return {"data": [{"time": day, "SplyCur": value} for day, value in levels.items()]}
        if section == "assets":
            return [
                {"id": "bitcoin", "last_updated": day, "circulating_supply": value}
                for day, value in levels.items()
            ]
        return [
            {"date": day, "totalCirculating": {"peggedUSD": value}}
            for day, value in levels.items()
        ]

batch = Batch()
client = Client()
if section == "network":
    coin_metrics(client, batch, "btc", date.fromisoformat(min(levels)), today)
elif section == "assets":
    gecko(client, batch, today)
else:
    stable_history(client, batch, "all", "Tether", today, coin="1", kind="Stablecoin")
batch.commit(ROOT)
`

test('crypto research HTTP shows revised supply derivatives for the same cached queries', async t => {
  const root = await mkdtemp(join(tmpdir(), 'crypto-supply-publication-'))
  process.env.SR_RUNTIME_ROOT = root
  t.after(async () => {
    delete process.env.SR_RUNTIME_ROOT
    await rm(root, { force: true, recursive: true })
  })
  const vite = await createServer({
    configFile: false,
    server: { middlewareMode: true },
    optimizeDeps: { noDiscovery: true },
    logLevel: 'silent',
  })
  t.after(() => vite.close())
  const { createLocalApi } = await vite.ssrLoadModule('/server/localApi.ts') as typeof import('../server/localApi.ts')
  const api = createLocalApi(join(checkoutRoot, 'frontend'), '/', 'dev')
  const server = createHttpServer((req, res) => {
    void api.handle(req, res, () => res.writeHead(404).end())
  })
  t.after(async () => {
    server.closeAllConnections()
    await new Promise<void>(resolve => server.close(() => resolve()))
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const address = server.address()
  assert(address && typeof address !== 'string')

  const publish = (section: string, levels: Record<string, number>) => {
    const result = spawnSync(python(checkoutRoot), ['-c', fixture, section, JSON.stringify(levels)], {
      cwd: checkoutRoot, encoding: 'utf8',
    })
    assert.equal(result.status, 0, result.stderr || String(result.error))
  }
  const points = async (section: string, metric: string) => {
    const url = new URL('/api/crypto/research', `http://127.0.0.1:${address.port}`)
    url.search = new URLSearchParams({ section, entity: section === 'stablecoins' ? 'coin:1' : 'btc', period: 'all', metric }).toString()
    const response = await fetch(url, { headers: { connection: 'close' } })
    const body = await response.json() as { metric: string, series: { points: [number, number][] }[] }
    assert.equal(response.status, 200, JSON.stringify(body))
    assert.equal(body.metric, metric)
    assert.equal(body.series.length, 1)
    return Object.fromEntries(body.series[0].points.map(([day, value]) => [new Date(day).toISOString().slice(0, 10), value]))
  }

  publish('stablecoins', { '2025-05-01': 100, '2025-05-07': 100, '2025-05-08': 130, '2025-05-09': 140, '2025-05-15': 170 })
  assert.deepEqual(await points('stablecoins', 'net'), { '2025-05-08': 30, '2025-05-09': 10 })
  assert.deepEqual(await points('stablecoins', 'week'), { '2025-05-08': 30, '2025-05-15': 40 })

  publish('stablecoins', { '2025-05-08': 80 })
  assert.deepEqual(await points('stablecoins', 'net'), { '2025-05-08': -20, '2025-05-09': 60 })
  assert.deepEqual(await points('stablecoins', 'week'), { '2025-05-08': -20, '2025-05-15': 90 })

  for (const section of ['network', 'assets']) {
    publish(section, { '2024-05-08': 100, '2025-05-08': 100, '2025-05-09': 110, '2026-05-08': 150 })
    assert.deepEqual(await points(section, 'supply_change'), { '2025-05-09': 10 })
    assert.deepEqual(await points(section, 'inflation'), { '2025-05-08': 0, '2026-05-08': 50 })

    publish(section, { '2024-05-08': 0, '2025-05-08': 120 })
    assert.deepEqual(await points(section, 'supply_change'), { '2025-05-09': -10 })
    assert.deepEqual(await points(section, 'inflation'), { '2026-05-08': 25 })
  }
})
