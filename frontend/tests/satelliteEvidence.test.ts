import assert from 'node:assert/strict'
import { test } from 'node:test'
import { satelliteAgeReference, satelliteHealth } from '../src/lib/satelliteEvidence.ts'

test('annual freshness uses the end of the observation year; disaster freshness uses event time', () => {
  assert.equal(satelliteAgeReference({time_precision:'year',observed_at:'2025-01-01',observation_end_at:'2025-12-31'}),'2025-12-31')
  assert.equal(satelliteAgeReference({time_precision:'second',observed_at:'2026-09-01',observation_end_at:'2026-12-01'}),'2026-09-01')
})

test('cached successful feed and source freshness expire without another sync', () => {
  const health = {latest_observation_at:'2026-10-10T00:00:00Z',feed_published_at:'2026-10-11T00:00:00Z',last_success_at:'2026-10-11T00:00:00Z'}
  assert.deepEqual(satelliteHealth(health,'gdacs',Date.parse('2026-10-11T12:00:00Z')),{observation:'observed',poll:'observed'})
  assert.deepEqual(satelliteHealth(health,'gdacs',Date.parse('2026-10-15T00:00:00Z')),{observation:'stale',poll:'stale'})
  assert.deepEqual(satelliteHealth({},'firms',Date.parse('2026-10-15T00:00:00Z')),{observation:'unavailable',poll:'unavailable'})
})
