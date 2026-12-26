import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { readDotEnv, setting } from '../server/infra/env.ts'
import { python } from '../server/infra/pythonCli.ts'

const repo = fileURLToPath(new URL('../..', import.meta.url))

test('Node and Python agree on shared dotenv syntax and process overrides', t => {
  const root = mkdtempSync(join(tmpdir(), 'shared-env-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const file = join(root, '.env')
  writeFileSync(file, [
    '# shared configuration',
    'EMPTY=',
    '  PADDED_EMPTY = \t ',
    'UNQUOTED=plain value  # trailing comment',
    'BARE_HASH=https://example.test/a#section # trailing comment',
    'LEADING_HASH=#literal',
    'COMMENT_ONLY= # empty with comment',
    'DOUBLE="two # literal words" # trailing comment',
    "SINGLE='  # literal  ' # trailing comment",
    'QUOTED_EMPTY="" # trailing comment',
    '\t export WHITESPACE \t=\t trimmed  ',
    'SR_SCHEDULER="1" # enable the scheduler',
    "SR_CRYPTO_LIVE='1' # enable the feed",
    '',
  ].join('\r\n'))

  const expected = {
    EMPTY: '', PADDED_EMPTY: '', UNQUOTED: 'plain value', DOUBLE: 'two # literal words',
    BARE_HASH: 'https://example.test/a#section', LEADING_HASH: '#literal', COMMENT_ONLY: '',
    SINGLE: '  # literal  ', QUOTED_EMPTY: '', WHITESPACE: 'trimmed', SR_SCHEDULER: '1', SR_CRYPTO_LIVE: '1',
  }
  assert.deepEqual(readDotEnv(file), expected)
  const names = Object.keys(expected)
  const childEnv = { ...process.env }
  for (const name of names) delete childEnv[name]
  const overrides = { SR_SCHEDULER: '0', SR_CRYPTO_LIVE: '' }
  const [values, resolved] = JSON.parse(execFileSync(python(repo), ['-c', [
    'import json, os, sys',
    'from dotenv import dotenv_values, load_dotenv',
    'values = dotenv_values(sys.argv[1])',
    'os.environ.update(json.loads(sys.argv[2]))',
    'load_dotenv(sys.argv[1], override=False)',
    'print(json.dumps([values, {name: os.environ[name] for name in values}]))',
  ].join('\n'), file, JSON.stringify(overrides)], { env: childEnv, encoding: 'utf8' }))

  assert.deepEqual(values, expected)
  const inherited = { ...process.env }
  try {
    for (const name of names) delete process.env[name]
    assert.equal(setting(root, 'SR_SCHEDULER'), '1')
    assert.equal(setting(root, 'SR_CRYPTO_LIVE'), '1')
    Object.assign(process.env, overrides)
    assert.deepEqual(Object.fromEntries(names.map(name => [name, setting(root, name)])), resolved)
    assert.deepEqual(resolved, { ...expected, ...overrides })
  } finally {
    for (const name of names) {
      if (inherited[name] === undefined) delete process.env[name]
      else process.env[name] = inherited[name]
    }
  }
})
