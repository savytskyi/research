import assert from 'node:assert/strict'
import { test } from 'node:test'
import { saxoRedirect } from '../server/routes/saxoAuth.ts'

test('Saxo returns to the dashboard host and its base path', () => {
  const redirect = (origin: string, base = '/oil/') => saxoRedirect(new URL(origin), base)
  assert.equal(redirect('http://127.0.0.1:5310'), 'http://localhost:5310/api/saxo/oauth/callback')
  assert.equal(redirect('http://dashboard.local'), 'http://dashboard.local/oil/api/saxo/oauth/callback')
  assert.equal(redirect('http://dashboard.local:5310', '/'), 'http://dashboard.local:5310/api/saxo/oauth/callback')
  assert.equal(redirect('https://research.example'), 'https://research.example/oil/api/saxo/oauth/callback')
  assert.equal(redirect('http://research.example'), null)
})
