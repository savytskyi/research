import assert from 'node:assert/strict'
import { test } from 'node:test'
import { selectReleases } from '../server/macro/macroCalendar.ts'
import type { Release } from '../shared/macro/calendar.ts'

const event = { name: 'Labour', country: 'JP', category: 'Labour', importance: 'High', unit: null, dashboard: null, indicator: null }
const release: Release = {
  event: 'jp-labour', date: '2026-12-15', scheduled_at: '2026-12-14T23:30:00+00:00',
  publisher_timezone: 'Asia/Tokyo', source: 'Statistics Bureau of Japan', source_url: 'https://www.stat.go.jp/',
  reference: null, title: null, meeting_start: null, tentative: false, actual: null, previous: null,
}
const calendar = { updated_at: '2026-12-10', events: { 'jp-labour': event }, sources: {},
  releases: [release, { ...release, date: '2026-12-16', scheduled_at: null }] }
const now = new Date('2026-12-10T00:00:00Z')

test('calendar uses the selected time zone for timed releases and publisher dates for date-only releases', () => {
  const filter = (query: string) => selectReleases(calendar, new URLSearchParams(query), now)
  assert.equal(filter('from=2026-12-15&to=2026-12-15&zone=Asia/Tokyo').total, 1)
  assert.equal(filter('from=2026-12-15&to=2026-12-15&zone=UTC').total, 0)
  assert.equal(filter('from=2026-12-16&to=2026-12-16&zone=Pacific/Honolulu&country=JP&category=Labour&importance=High').total, 1)
  assert.equal(filter('country=EU').total, 0)
  assert.equal(filter('event=jp-labour').total, 0)
  assert.equal(filter('view=all&event=jp-labour').total, 2)
})
