import assert from 'node:assert/strict'
import { test } from 'node:test'
import { errorSummary } from '../server/infra/errorSummary.ts'
import { isCrossSiteRead } from '../server/infra/httpRequest.ts'

test('another website cannot start API reads, but links and local clients still work', () => {
  assert.equal(isCrossSiteRead({ 'sec-fetch-site': 'cross-site', 'sec-fetch-mode': 'no-cors' }), true)
  assert.equal(isCrossSiteRead({ 'sec-fetch-site': 'cross-site', 'sec-fetch-mode': 'cors' }), true)
  // The Saxo sign-in returns to the callback through a redirect from another site.
  assert.equal(isCrossSiteRead({ 'sec-fetch-site': 'cross-site', 'sec-fetch-mode': 'navigate' }), false)
  assert.equal(isCrossSiteRead({ 'sec-fetch-site': 'same-origin', 'sec-fetch-mode': 'cors' }), false)
  assert.equal(isCrossSiteRead({}), false)
})

test('the logged cause of a server error contains no credentials', () => {
  const env = { EIA_API_KEY: 'abcd1234', HOME: '/home/me' }
  const cause = new TypeError('GET https://x.test/v2?api_key=other-key&length=5 failed\n  for abcd1234 in /home/me')
  assert.equal(errorSummary(cause, env), 'TypeError: GET https://x.test/v2?api_key=[redacted]&length=5 failed for [redacted] in /home/me')
  assert.equal(errorSummary(new Error('Authorization: Bearer abc.def'), {}), 'Error: Authorization: [redacted]')
  assert.equal(errorSummary(new Error("KeyError: 'series'"), {}), "Error: KeyError: 'series'")
  assert.equal(errorSummary(new Error('x'.repeat(2000)), {}).length, 507)
})
