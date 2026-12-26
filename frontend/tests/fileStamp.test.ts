import assert from 'node:assert/strict'
import { mkdtemp, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { fileStamp } from '../server/infra/fileStamp.ts'

test('an empty or missing SQLite WAL stamps the same; content and other files keep mtime:size', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'stamp-'))
  try {
    const wal = join(dir, 'events.sqlite3-wal')
    assert.equal(await fileStamp(wal), '-')
    // SQLite recreates the deleted log empty on the next open: same content, so the same stamp.
    await writeFile(wal, '')
    assert.equal(await fileStamp(wal), '-')
    await writeFile(wal, 'frames')
    const s = await stat(wal)
    assert.equal(await fileStamp(wal), `${s.mtimeMs}:6`)
    const empty = join(dir, 'index.json')
    await writeFile(empty, '')
    const e = await stat(empty)
    assert.equal(await fileStamp(empty), `${e.mtimeMs}:0`)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})

test('real SQLite WAL writes, checkpoints and truncation all change the database stamp', async () => {
  const { DatabaseSync } = await import('node:sqlite')
  const dir = await mkdtemp(join(tmpdir(), 'stamp-db-'))
  const pause = () => new Promise(resolve => setTimeout(resolve, 15))
  try {
    const path = join(dir, 'catalog.sqlite3')
    const stamp = async () => (await Promise.all([path, `${path}-wal`].map(fileStamp))).join('|')
    const db = new DatabaseSync(path)
    db.exec('PRAGMA journal_mode=WAL; CREATE TABLE t(v INTEGER)')
    db.exec('PRAGMA wal_checkpoint(TRUNCATE)')
    const seen = new Set([await stamp()])
    const step = async (sql: string) => {
      await pause()
      db.exec(sql)
      const next = await stamp()
      assert.ok(!seen.has(next), `stamp unchanged after: ${sql}`)
      seen.add(next)
    }
    await step('INSERT INTO t VALUES (1)')              // frames appended to the WAL
    await step('INSERT INTO t VALUES (2)')
    await step('PRAGMA wal_checkpoint(TRUNCATE)')       // WAL emptied (stamps '-'); the database file changed
    await step('INSERT INTO t VALUES (3)')              // empty WAL reused
    await step('UPDATE t SET v = v + 1')
    db.close()                                          // last connection: checkpoint and delete the WAL
    await pause()
    const closed = await stamp()
    assert.ok(!seen.has(closed) || closed.endsWith('|-'))
    // Reopening and reading only (no write) must not look like a change once the empty WAL is recreated.
    const reader = new DatabaseSync(path)
    reader.prepare('SELECT COUNT(*) FROM t').get()
    assert.equal(await stamp(), closed)
    reader.close()
  } finally { await rm(dir, { recursive: true, force: true }) }
})

test('a DuckDB database is stamped by identity: in-place writes keep the stamp, a replaced file changes it', async () => {
  const { mkdtemp, writeFile, rename, rm } = await import('node:fs/promises')
  const { tmpdir } = await import('node:os')
  const { join } = await import('node:path')
  const dir = await mkdtemp(join(tmpdir(), 'stamp-duckdb-'))
  try {
    const db = join(dir, 'options.duckdb')
    await writeFile(db, 'v1')
    const first = await fileStamp(db)
    await writeFile(db, 'v2 longer')            // checkpoint of a derived-cache write: same file
    assert.equal(await fileStamp(db), first)
    await writeFile(join(dir, 'restored'), 'v1')
    await rename(join(dir, 'restored'), db)     // restore from a backup: a new file
    assert.notEqual(await fileStamp(db), first)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
