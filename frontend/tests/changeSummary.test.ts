import assert from 'node:assert/strict'
import test from 'node:test'
import { chartRevision, chartUnreadSources, mergeUnread, nodeUnreadSources, type ReadState } from '../src/lib/changeIndicators.ts'
import { describeEntries, formatRange, summarizeChanges, summaryText } from '../src/lib/changeSummary.ts'
import type { ChangeEntry, SourceFreshness, SourceFreshnessResponse } from '../shared/types/dataSources.ts'

function source(id: string, name: string, revision: number, changes: ChangeEntry[], lastUpdated: string | null = null): SourceFreshness {
  return {
    id, name, publisher: null, url: null, release: null, health: 'current', data_through: null,
    last_updated: lastUpdated, last_updated_basis: null, revision, changes, publication: null,
    collection: { rule: null, state: null, last_check: null, next_check: null, last_success: null }
  }
}

const entry = (revision: number, at: string, items: ChangeEntry['items'], through: ChangeEntry['through'] = null, datasets?: string[]): ChangeEntry =>
  ({ revision, at, items, through, ...(datasets ? { datasets } : {}) })

const DATA: SourceFreshnessResponse = {
  generated_at: '2026-11-06T12:00:00Z',
  catalog: {},
  sources: {
    eia_weekly: source('eia_weekly', 'EIA Weekly Petroleum Status Report', 8, [
      entry(6, '2026-10-29T15:00:00Z', [{ kind: 'report' }, { kind: 'observations', count: 40 }], { from: '2026-10-17', to: '2026-10-24' }),
      entry(
        7,
        '2026-11-05T15:35:00Z',
        [
          { kind: 'report' },
          {
            kind: 'observations',
            count: 16,
            from: '2026-10-31',
            to: '2026-10-31'
          }
        ],
        {
          from: '2026-10-24',
          to: '2026-10-31'
        }
      ),
      entry(8, '2026-11-06T07:20:00Z', [{ kind: 'revision', count: 26, from: '2023-01-06', to: '2025-12-26' }], null, ['petroleum_inventory_detail'])
    ]),
    fred: source(
      'fred',
      'FRED',
      3,
      [entry(
        3,
        '2026-11-05T22:03:00Z',
        [{
          kind: 'observations',
          count: 2,
          from: '2026-11-04',
          to: '2026-11-04'
        }],
        null,
        ['wti_daily']
      )]
    ),
    opec: source('opec', 'OPEC MOMR', 5, [], '2026-11-01T10:00:00Z'),   // revisions from before the change log existed
    gie: source(
      'gie',
      'GIE AGSI',
      2,
      [entry(
        2,
        '2026-11-04T00:00:00Z',
        [
          {
            kind: 'backfill',
            count: 12000,
            from: '2011-10-28',
            to: '2025-06-02'
          },
          {
            kind: 'added',
            count: 400
          }
        ]
      )]
    )
  }
}

test('period ranges are as short as stays unambiguous', () => {
  assert.equal(formatRange('2023-01-06', '2025-12-26'), '2023–2025')
  assert.equal(formatRange('2026-01', '2026-10'), 'Jan–Oct 2026')
  assert.equal(formatRange('2026-10-28', '2026-11-04'), '28 Oct–4 Nov 2026')
  assert.equal(formatRange('2026-11-03', '2026-11-05'), '3–5 Nov 2026')
  assert.equal(formatRange('2024-10-25', '2024-10-25'), '25 Oct 2024')
  assert.equal(formatRange('2020', '2024'), '2020–2024')
  assert.equal(formatRange(undefined, undefined), '')
})

test('each kind of change gets its own short line', () => {
  const eia = DATA.sources.eia_weekly.changes!
  assert.deepEqual(describeEntries([eia[1]]), ['New report · data through 31 Oct 2026', '16 new observations (31 Oct 2026)'])
  assert.deepEqual(describeEntries(eia), [
    '2 new reports · data through 31 Oct 2026',
    '56 new observations',                           // one entry had no periods: no partial range
    'Historical data revised: 2023–2025 (26 values)'
  ])
  assert.deepEqual(describeEntries(DATA.sources.gie.changes!), ['Backfill: 12,000 older observations (2011–2025)', '400 observations added'])
  assert.deepEqual(describeEntries([entry(1, 'x', [{ kind: 'revision' }])]), ['Historical data revised'])
  assert.deepEqual(describeEntries([entry(1, 'x', [{ kind: 'change' }])]), ['Data updated'])
  assert.deepEqual(describeEntries([entry(1, 'x', [{ kind: 'report', released: '2026-11-06' }])]), ['New report (released 6 Nov 2026)'])
  assert.deepEqual(describeEntries([], 2), ['Data updated'])
  assert.deepEqual(describeEntries([eia[2]], 1), ['Historical data revised: 2023–2025 (26 values)', '+ 1 earlier change without details'])
})

// eia_weekly viewed at 6 on this chart, never on the other EIA chart (baseline 5).
const READS: ReadState = {
  baseline: { eia_weekly: 5, fred: 2, opec: 3, gie: 2 },
  charts: { '/eia|eia_weekly|0': { page: '/eia', seen: { eia_weekly: 6 } } },
  pages: { '/eia': [{ key: '/eia|eia_weekly|0', sources: ['eia_weekly'] }, { key: '/eia|eia_weekly|1', sources: ['eia_weekly'] }] }
}

test('a chart summarizes only the revisions above the one viewed on it', () => {
  const unread = chartUnreadSources(chartRevision(DATA, ['eia_weekly']), READS, '/eia|eia_weekly|0')
  assert.deepEqual(unread, [{ source: 'eia_weekly', seen: 6 }])
  const summary = summarizeChanges(DATA, unread)
  assert.equal(summary.at, '2026-11-06T07:20:00Z')
  assert.deepEqual(summary.sources.map((item) => [item.name, item.lines, item.datasets]), [[
    'EIA Weekly Petroleum Status Report',
    ['New report · data through 31 Oct 2026', '16 new observations (31 Oct 2026)', 'Historical data revised: 2023–2025 (26 values)'],
    ['petroleum_inventory_detail']
  ]])
  assert.match(summaryText(summary), /^EIA Weekly Petroleum Status Report: New report/)
  // Revisions logged before the change log existed still say something.
  assert.deepEqual(summarizeChanges(DATA, [{ source: 'opec', seen: 3 }]).sources[0].lines, ['Data updated'])
  assert.deepEqual(summarizeChanges(DATA, [{ source: 'fred', seen: 3 }]).sources, [], 'nothing above the viewed revision')
})

test('sections and tabs merge their charts from the oldest revision viewed, newest change first', () => {
  assert.deepEqual(
    mergeUnread([
      [{
        source: 'a',
        seen: 4
      }],
      [
        {
          source: 'a',
          seen: 2
        },
        {
          source: 'b',
          seen: 1
        }
      ]
    ]),
    [
      {
        source: 'a',
        seen: 2
      },
      {
        source: 'b',
        seen: 1
      }
    ]
  )
  const tab = { children: [{ page: '/eia', sources: ['eia_weekly'] }, { page: '/markets', sources: ['fred', 'gie'] }] }
  const unread = nodeUnreadSources(DATA, READS, tab)
  assert.deepEqual(unread, [{ source: 'eia_weekly', seen: 5 }, { source: 'fred', seen: 2 }])  // chart 1 never viewed: from the baseline
  const summary = summarizeChanges(DATA, unread)
  assert.deepEqual(summary.sources.map((item) => item.source), ['eia_weekly', 'fred'])
  assert.deepEqual(summary.sources[0].lines[0], '2 new reports · data through 31 Oct 2026')
  assert.deepEqual(summary.sources[1].lines, ['2 new observations (4 Nov 2026)'])
  const limited = summarizeChanges(DATA, unread, 1)
  assert.equal(limited.more, 1)
  assert.match(summaryText(limited), /\+1 more source$/)
})
