import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdir, mkdtemp, rm, utimes, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { DatasetIntegrityError, fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

test('model and feature charts attach build metadata only to its matching dataset', async () => {
  const root = await mkdtemp(join(tmpdir(), 'model-publication-'))
  process.env.SR_RUNTIME_ROOT = root
  setDatasetBackend(fileDatasetBackend)
  try {
    const { loadModel } = await import('../server/catalog/catalogData.ts')
    const directory = join(root, 'data', 'model')
    await mkdir(directory, { recursive: true })
    for (const features of [false, true]) {
      const file = join(directory, features ? 'oil_monthly_features' : 'oil_monthly_model_table')
      const generation = '2026-01-02T10:00:00Z'
      const csv = 'date,close,close_month_complete\n2026-01-01,85,False\n'
      const digest = createHash('sha256').update(csv).digest('hex')
      await writeFile(file + '.csv', csv)
      await writeFile(file + '.meta.json', JSON.stringify({
        generated_at: generation,
        model_table_sha256: features ? 'producer fingerprint' : digest,
        ...(features ? { features_sha256: digest } : {}),
        completeness: { close: 'close_month_complete' },
      }))
      const response = await loadModel(features)
      assert.equal(response.meta.generatedAt, generation)
      assert.deepEqual(response.meta.completeness, { close: 'close_month_complete' })
      assert.equal(response.points[0]?.close_month_complete, false)

      await writeFile(file + '.csv', csv.replace('85,False', '100,True'))
      const revised = new Date(Date.now() + 1_000)
      await utimes(file + '.csv', revised, revised)
      await assert.rejects(loadModel(features), DatasetIntegrityError)

      await rm(file + '.meta.json')
      const legacy = await loadModel(features)
      assert.equal(legacy.meta.generatedAt, null)
      assert.equal(legacy.meta.completeness, null)
      assert.equal(legacy.points[0]?.close, 100)
    }
  } finally {
    setDatasetBackend(null)
    delete process.env.SR_RUNTIME_ROOT
    await rm(root, { recursive: true, force: true })
  }
})
