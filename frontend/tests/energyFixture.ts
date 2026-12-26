/**
 * Energy catalog fixtures for frontend tests: series ingested into a temporary root's own fundamentals.duckdb and
 * published as a generation (energy/generation.py) by the real Python code, so tests exercise energy/serve.py and
 * server/energy/energyDb.ts end to end. Never touches production (tests/setup.ts clears the storage variables).
 */
import { execFileSync } from 'node:child_process'
import { mkdirSync, copyFileSync } from 'node:fs'
import { resolve } from 'node:path'

const REPO = resolve(import.meta.dirname, '../..')

export type FixtureSeries = {
  source: string; dataset?: string; name: string; country?: string | null; commodity?: string; product?: string; metric?: string
  frequency?: string; unit?: string; title?: string; scope?: string; region?: string; origin_country?: string; metadata?: Record<string, unknown>
  points: Array<[string, number | null]>
}

const SCRIPT = `
import json, sys
from pathlib import Path
from backend.markets.energy.store import Store
from backend.markets.energy.models import Observation, Series
from backend.markets.energy import generation
root, spec = Path(sys.argv[1]), json.loads(sys.argv[2])
store = Store(root)
try:
    if spec.get('python'):
        exec(spec['python'], dict(store=store, root=root))
    groups = {}
    for s in spec['series']:
        groups.setdefault((s['source'], s.get('dataset') or 'fixture'), []).append(s)
    for (source, dataset), rows in groups.items():
        path = root / f'input-{source}-{dataset}.json'.replace(' ', '_')
        path.write_text(json.dumps(rows))
        def loader(content, rows=rows):
            out = []
            for s in rows:
                d = Series(s['source'], s['name'], s.get('country'), s.get('commodity', 'oil'), s.get('product', 'crude'),
                           s.get('metric', 'production'), s.get('frequency', 'monthly'), s.get('unit', 'kb/d'),
                           s.get('title') or s['name'], region=s.get('region'), scope=s.get('scope', 'national'),
                           origin_country=s.get('origin_country'), metadata=s.get('metadata') or {})
                out.append((d, [Observation(p, v, v, s.get('unit', 'kb/d'), {}) for p, v in s['points']]))
            return out
        assert store.ingest(source, dataset, loader, path), (source, dataset)
    if spec.get('publish', True):
        summary = generation.publish(store, log=lambda *a: None)
    else:
        summary = None
    if spec.get('after'):
        exec(spec['after'], dict(store=store, root=root))
    ids = {r['title']: r['id'] for r in store.db.execute("SELECT id, json_extract_string(definition, '$.title') AS title FROM series")}
    print(json.dumps(dict(summary=summary, ids=ids)))
finally:
    store.close()
`

/** Ingest ``series`` into ``root`` and publish a generation; returns {summary, ids: {title: series id}}. */
export function publishEnergy(root: string, series: FixtureSeries[], options: { python?: string; after?: string; publish?: boolean } = {}) {
  mkdirSync(resolve(root, 'config'), { recursive: true })
  copyFileSync(resolve(REPO, 'config/countries.json'), resolve(root, 'config/countries.json'))
  const out = execFileSync(resolve(REPO, '.venv/bin/python'), ['-c', SCRIPT, root, JSON.stringify({ series, ...options })],
    { cwd: REPO, env: { ...process.env, PYTHONPATH: REPO }, maxBuffer: 64 * 1024 * 1024 }).toString()
  return JSON.parse(out.trim().split('\n').at(-1)!) as { summary: Record<string, unknown> | null; ids: Record<string, string> }
}
