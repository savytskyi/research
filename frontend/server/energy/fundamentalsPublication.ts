import { open, readFile } from 'node:fs/promises'
import { resolve } from 'node:path'

const GAS_VERSION = 9

// The scheduler revalidates the publication each tick. A standalone web
// installation and an interrupted publication can still use the live loader.
async function readPublication(root: string, name: string, version: number) {
  const base = resolve(root, 'state', 'fundamentals', `${name}-v${version}`)
  const file = await open(`${base}.json`, 'r').catch(error => {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw error
  })
  if (!file) return null
  try {
    const { ino, mtimeMs } = await file.stat()
    if (Date.now() - mtimeMs > 180_000) return null
    return { base, ino, body: await file.readFile() }
  } finally {
    await file.close()
  }
}

export async function publishedFundamentals(root: string, name: string, version = name === 'gas' ? GAS_VERSION : 3): Promise<Buffer | null> {
  return (await readPublication(root, name, version))?.body ?? null
}

export async function publishedGasFundamentals(root: string, latestGeneration: () => Promise<number | null>): Promise<Buffer | null> {
  const published = await readPublication(root, 'gas', GAS_VERSION)
  if (!published) return null
  const generation = await latestGeneration()
  if (JSON.parse(published.body.toString()).energy_generation === generation) return published.body

  // A revalidation can confirm that a newer generation has equivalent inputs
  // while retaining the original score and its provenance.
  try {
    const manifest = JSON.parse(await readFile(`${published.base}.inputs.json`, 'utf8'))
    if (manifest?.inode === published.ino && manifest.deadline > Date.now() / 1000
      && manifest.probe?.['energy.catalog']?.generation === generation) return published.body
  } catch (error) {
    if (!(error instanceof SyntaxError) && (error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  }
  return null
}
