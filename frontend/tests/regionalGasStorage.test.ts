import test from 'node:test'
import assert from 'node:assert/strict'
import { copyFile, mkdir, mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import { searchChartDatasets } from '../server/charts/chartDatasets.ts'
import { loadCommodities } from '../server/markets/commodities.ts'
import { energyHistory } from '../server/energy/energy.ts'
import { publishEnergy } from './energyFixture.ts'

test('regional storage repair reaches the balance and chart APIs end to end', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'regional-gas-storage-'))
  try {
    await mkdir(resolve(root, 'config'))
    for (const file of ['eia_series.json', 'eia_gas_monthly.json']) {
      await copyFile(new URL(`../../config/${file}`, import.meta.url), resolve(root, 'config', file))
    }
    const regions = [
      ['east', 'East', 31, 915, 904],
      ['midwest', 'Midwest', 32, 1104, 1085],
      ['mountain', 'Mountain', 34, 259, 256],
      ['pacific', 'Pacific', 35, 299, 297],
      ['south_central', 'South Central', 33, 1257, 1269],
    ] as const
    publishEnergy(root, [], { publish: false, python: `
import json
import pandas as pd
from backend.collectors.eia.gas_weekly import repair_regional_storage
from backend.markets.energy.sync import publish_weekly_gas_storage
from backend.storage import datasets, for_root

regions = ${JSON.stringify(regions)}
payloads = {code: [previous, latest] for _, _, code, previous, latest in regions}
payloads[48] = [3834, 3811]
legacy = {"mountain": 33, "pacific": 34, "south_central": 35}
config = json.loads((root / "config/eia_series.json").read_text())
weekly = {name: cfg for name, cfg in config.items() if cfg.get("release_schedule") == "eia_wngsr"}
storage = for_root(root)
with storage.write("fundamentals"):
    for region, _, code, _, _ in [*regions, ["", "", 48, 3834, 3811]]:
        code = legacy.get(region, code)
        name = f"us_working_gas_storage_{region + '_' if region else ''}weekly"
        frame = pd.DataFrame({
            "period": ["2026-11-27", "2026-12-04"], "series": f"NW2_EPG0_SWO_R{code}_BCF",
            "value": payloads[code], "units": "BCF", "first_seen_at": "2026-12-10T16:00:00+00:00",
        })
        datasets.write(storage, "clean.eia." + name, frame)
repair_regional_storage(root, weekly)
publish_weekly_gas_storage(root, weekly)
` })
    const response = await loadCommodities(root, 'natural-gas/balance')
    assert.ok(response && 'regionalStorage' in response)
    const { regionalStorage } = response
    assert.deepEqual(regionalStorage.series.map(series => series.label), regions.map(region => region[1]))
    const [previous, latest] = regionalStorage.points
    assert.equal(latest.date, '2026-12-04')
    let total = 0
    for (const [region, label, code, priorBcf, latestBcf] of regions) {
      const field = `us_working_gas_storage_${region}_weekly`
      assert.equal(previous[field], priorBcf)
      assert.equal(latest[field], latestBcf)
      total += Number(latest[field])
      const publisherId = `NW2_EPG0_SWO_R${code}_BCF`
      const { datasets } = await searchChartDatasets(root, publisherId)
      assert.equal(datasets.length, 1)
      assert.equal(datasets[0].title, `${label} working natural gas in underground storage`)
      const history = await energyHistory(root, datasets[0].id.replace(/^energy:/, ''))
      assert.equal(history.meta.source_series_id, publisherId)
      assert.deepEqual(history.points.map(({ date, value }) => [date, value]), [
        ['2026-11-27', priorBcf], ['2026-12-04', latestBcf],
      ])
    }
    assert.equal(total, 3811)
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})
