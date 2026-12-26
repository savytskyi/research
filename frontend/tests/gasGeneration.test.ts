import test from 'node:test'
import assert from 'node:assert/strict'
import { copyFile, mkdir, mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import { loadCommodities } from '../server/markets/commodities.ts'
import { energyHistory } from '../server/energy/energy.ts'
import { stopEnergyWorkers } from '../server/energy/energyDb.ts'
import { publishEnergy } from './energyFixture.ts'

test('EIA-930 latest revisions and UTC coverage reach the natural gas balance end to end', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'eia930-balance-'))
  try {
    await mkdir(resolve(root, 'config'))
    for (const file of ['eia_series.json', 'eia_gas_monthly.json']) {
      await copyFile(new URL(`../../config/${file}`, import.meta.url), resolve(root, 'config', file))
    }
    const dataset = 'us_gas_fired_net_generation_hourly'
    const { ids } = publishEnergy(root, [], { python: `
from datetime import datetime, timedelta
import pandas as pd
from backend.storage import datasets, for_root
from backend.markets.energy.adapters import eia_loader
from backend.markets.energy.eia930 import DATASET

start = datetime(2026, 8, 1)
hours = [(start + timedelta(hours=i)).isoformat(timespec="hours") for i in range(1, 25)]
records = [(hour, 10, "megawatthours", "EIA930.US48.NG.H") for hour in hours]
records[-1] = (hours[-1], 15, "megawatthours", "EIA930.US48.NG.H")
records.append(("2026-08-02T03", 0, "megawatthours", "EIA930.US48.NG.H"))
storage = for_root(root)
frame = pd.DataFrame(records, columns=["hour_ending_utc", "value", "units", "series"])
with storage.write("fundamentals"):
    datasets.write(storage, f"clean.eia.{DATASET}", frame)
assert store.ingest("EIA", DATASET, eia_loader(DATASET, config_path=root / "config/eia_series.json"),
                    root / f"data/clean/eia/{DATASET}.csv")
`, after: `
import pandas as pd
from backend.storage import datasets, for_root
from backend.markets.energy.eia930 import DATASET
storage = for_root(root)
with storage.write("fundamentals"):
    datasets.write(storage, f"clean.eia.{DATASET}", pd.DataFrame([{
        "hour_ending_utc": "2026-08-03T03", "value": 99,
        "units": "megawatthours", "series": "EIA930.US48.NG.H",
    }]))
from datetime import datetime, timezone
from backend.orchestration.publication_status import generation
status = generation(root, datetime(2026, 8, 3, 5, tzinfo=timezone.utc))
assert status["latest"] == "2026-08-02T03:00:00+00:00", status
assert status["complete_through"] == "2026-08-01", status
assert status["covered_intervals"] == 1, status
` })
    const response = await loadCommodities(root, 'natural-gas/balance')
    assert.ok(response && 'generationLatest' in response)
    assert.deepEqual(response.generation.map(({ date, value, observedHours }) => [date, value, observedHours]), [
      ['2026-08-01', 245, 24],
      ['2026-08-02', null, 1],
    ])
    assert.deepEqual(response.generationHourly.slice(-4).map(({ date, value }) => [date, value]), [
      ['2026-08-02T00:00:00+00:00', 15],
      ['2026-08-02T01:00:00+00:00', null],
      ['2026-08-02T02:00:00+00:00', null],
      ['2026-08-02T03:00:00+00:00', 0],
    ])
    const history = await energyHistory(root, Object.values(ids)[0])
    assert.equal(history.meta.dataset, dataset)
    const published = history.points.at(-1)
    assert.equal(published?.date, response.generationLatest?.date)
    assert.equal(published?.value, response.generationLatest?.value)
    assert.equal(response.generationLatest?.value, 0)
    assert.deepEqual(response.generationLatest?.windows['24h'], { average: 215 / 22, observedHours: 22, expectedHours: 24 })
    assert.equal(response.generationLatest?.yoy, null)
  } finally {
    stopEnergyWorkers()
    await rm(root, { recursive: true, force: true })
  }
})

test('monthly EIA gas uses published catalog rates and period identities in Balance and Data Explorer end to end', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'eia-monthly-balance-'))
  try {
    await mkdir(resolve(root, 'config'))
    for (const file of ['eia_series.json', 'eia_gas_monthly.json']) {
      await copyFile(new URL(`../../config/${file}`, import.meta.url), resolve(root, 'config', file))
    }
    const empty = await loadCommodities(root, 'natural-gas/balance')
    assert.ok(empty && 'balanceMonth' in empty)
    assert.equal(empty.balanceMonth, null)
    assert.deepEqual(empty.balance, [])

    const { ids } = publishEnergy(root, [], { python: `
from backend.markets.energy import gas_monthly
from backend.storage import datasets, for_root

storage = for_root(root)
for dataset in gas_monthly.datasets(root):
    if dataset.name not in ("gas_dry_production", "gas_pipeline_imports"):
        continue
    cfg = gas_monthly.definitions(root)[dataset.name]
    data = f'period,series,units,value\\n2024-02,{cfg["series_id"]},MMCF,29000\\n'
    if dataset.name == "gas_dry_production":
        data += f'2024-03,{cfg["series_id"]},MMCF,62000\\n'
    datasets.write_text(storage, f"clean.eia.{dataset.name}", data, legacy_path=root / dataset.path)
    assert store.ingest("EIA", dataset.name, dataset.loader, root / dataset.path)
` })
    const response = await loadCommodities(root, 'natural-gas/balance')
    assert.ok(response && 'balanceMonth' in response)
    assert.equal(response.balanceMonth, '2024-03-01')
    const production = response.balance.find(item => item.id === 'gas_dry_production')
    assert.deepEqual(production?.points, [{ date: '2024-02-01', value: 1 }, { date: '2024-03-01', value: 2 }])
    const history = await energyHistory(root, ids['U.S. natural gas · Dry production'])
    assert.equal(history.meta.frequency, 'monthly')
    assert.equal(history.meta.unit, 'bcf/d')
    assert.equal(history.meta.source_series_id, production?.code)
    assert.deepEqual(history.points.map(({ date, value }) => ({ date, value })), production?.points)
    assert.equal(response.balance.find(item => item.id === 'gas_pipeline_imports')?.points.at(-1)?.date, '2024-02-01')
  } finally {
    stopEnergyWorkers()
    await rm(root, { recursive: true, force: true })
  }
})

test('Gas Balance isolates unavailable inputs and keeps published peers and Explorer history end to end', async () => {
  const root = await mkdtemp(resolve(tmpdir(), 'gas-balance-partial-'))
  try {
    await mkdir(resolve(root, 'config'))
    for (const file of ['eia_series.json', 'eia_gas_monthly.json']) {
      await copyFile(new URL(`../../config/${file}`, import.meta.url), resolve(root, 'config', file))
    }
    const { ids } = publishEnergy(root, [{
      source: 'EIA', name: 'EIA930.US48.NG.H', country: 'US', frequency: 'hourly',
      dataset: 'us_gas_fired_net_generation_hourly', points: [['2026-08-02T03:00:00+00:00', 5]]
    }, {
      source: 'EIA', name: 'NW2_EPG0_SWO_R31_BCF', country: 'US', frequency: 'weekly',
      dataset: 'us_working_gas_storage_east_weekly', points: [['2026-08-07', 905]]
    }], { python: `
from backend.markets.energy import gas_monthly
from backend.storage import datasets, for_root

storage = for_root(root)
for dataset in gas_monthly.datasets(root):
    if dataset.name not in ("gas_dry_production", "gas_pipeline_imports"):
        continue
    cfg = gas_monthly.definitions(root)[dataset.name]
    data = f'period,series,units,value\\n2024-02,{cfg["series_id"]},MMCF,29000\\n'
    datasets.write_text(storage, f"clean.eia.{dataset.name}", data, legacy_path=root / dataset.path)
    assert store.ingest("EIA", dataset.name, dataset.loader, root / dataset.path)
`, after: `
with store.db.write() as con:
    con.execute(
        "UPDATE energy_series_derived SET history_sha256='broken' WHERE source_series_id=? OR dataset=?",
        ["EIA930.US48.NG.H", "gas_pipeline_imports"],
    )
` })
    const response = await loadCommodities(root, 'natural-gas/balance')
    assert.ok(response && 'regionalStorage' in response)
    assert.deepEqual(response.errors, {
      regionalStorage: null,
      generation: 'Gas-fired generation is unavailable.',
      balance: null,
      benchmarks: null,
    })
    assert.deepEqual(response.generation, [])
    assert.deepEqual(response.benchmarks, [])
    assert.equal(response.regionalStorage.points.at(-1)?.us_working_gas_storage_east_weekly, 905)
    const imports = response.balance.find(item => item.id === 'gas_pipeline_imports')
    assert.equal(imports?.unavailable, true)
    assert.deepEqual(imports?.points, [])
    const production = response.balance.find(item => item.id === 'gas_dry_production')
    const history = await energyHistory(root, ids['U.S. natural gas · Dry production'])
    assert.deepEqual(production?.points, history.points.map(({ date, value }) => ({ date, value })))
  } finally {
    stopEnergyWorkers()
    await rm(root, { recursive: true, force: true })
  }
})
