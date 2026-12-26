import assert from 'node:assert/strict'
import test from 'node:test'
import { publicMessage } from '../server/plugins/runtime.ts'

test('recorded plugin errors name no credentials or folders', () => {
  assert.equal(publicMessage('git failed for https://user:secret@example.com/a.git'), 'git failed for https://example.com/a.git')
  assert.equal(publicMessage("ENOENT: open '/srv/example/private/data.sqlite3'"), "ENOENT: open '…/data.sqlite3'")
  assert.equal(publicMessage('Request /runs failed with 503'), 'Request /runs failed with 503')
})
