import test from 'node:test'
import assert from 'node:assert/strict'
import { defaultRange, parseCodes, periodLabel, priorPeriod, pushRecent, rankChanges, regionsOf, searchCountries, toggleCode, windowChange } from '../src/lib/energyExplorer.ts'
import { availableRanges } from '../src/lib/energy.ts'

const countries = [
  { iso2: 'US', iso3: 'USA', display_name: 'United States', region: 'Americas' },
  { iso2: 'GB', iso3: 'GBR', display_name: 'United Kingdom of Great Britain and Northern Ireland', region: 'Europe', aliases: ['UK', 'Britain'] },
  { iso2: 'AE', iso3: 'ARE', display_name: 'United Arab Emirates', region: 'Asia' },
  { iso2: 'SA', iso3: 'SAU', display_name: 'Saudi Arabia', region: 'Asia' },
  { iso2: 'AQ', iso3: 'ATA', display_name: 'Antarctica', region: 'Antarctica' },
]

test('country search ranks exact ISO codes, then name prefixes, then word and alias matches', () => {
  assert.deepEqual(searchCountries(countries, 'us').map(c => c.iso2), ['US'])
  assert.deepEqual(searchCountries(countries, 'united').map(c => c.iso2), ['AE', 'GB', 'US'])
  assert.deepEqual(searchCountries(countries, 'arabia').map(c => c.iso2), ['SA'])
  assert.deepEqual(searchCountries(countries, 'britain').map(c => c.iso2), ['GB'])
  assert.deepEqual(searchCountries(countries, '', 'Asia').map(c => c.iso2), ['SA', 'AE'])
  assert.deepEqual(regionsOf(countries), ['Americas', 'Asia', 'Europe'])
})

test('recent and comparison lists stay de-duplicated and bounded', () => {
  assert.deepEqual(pushRecent(['SA', 'US', 'GB'], 'US'), ['US', 'SA', 'GB'])
  assert.equal(pushRecent(['A1', 'A2', 'A3'], 'A4', 3).length, 3)
  assert.deepEqual(toggleCode(['US', 'SA'], 'US'), ['SA'])
  assert.deepEqual(toggleCode(['US'], 'SA'), ['US', 'SA'])
  assert.deepEqual(parseCodes('us, sa,US,bad,'), ['US', 'SA'])
})

test('long histories open on a recent window that the frequency offers', () => {
  assert.equal(defaultRange('monthly', availableRanges([], 'monthly')), '10Y')
  assert.equal(defaultRange('daily', availableRanges([], 'daily')), '1Y')
  assert.equal(defaultRange('weekly', availableRanges([], 'weekly')), '5Y')
  assert.equal(defaultRange('hourly', ['MAX']), 'MAX')
})

test('window change uses the first and last numeric observations and refuses a zero base', () => {
  const change = windowChange([
    {
      date: '2020-01-01',
      value: null
    },
    {
      date: '2020-02-01',
      value: 100
    },
    {
      date: '2020-03-01',
      value: 110
    },
    {
      date: '2020-04-01',
      value: null
    }
  ])
  assert.deepEqual(change, { startDate: '2020-02-01', endDate: '2020-03-01', start: 100, end: 110, abs: 10, pct: 10 })
  assert.equal(windowChange([{ date: '2020-01-01', value: 0 }, { date: '2020-02-01', value: 5 }])?.pct, null)
  assert.equal(windowChange([{ date: '2020-01-01', value: 1 }]), null)
  assert.equal(periodLabel('2026-06-01', 'monthly'), '2026-06')
  assert.equal(periodLabel('2026-07-01', 'quarterly'), '2026-Q3')
})

test('comparison periods are exact; weekly dates may shift by up to three days', () => {
  const monthly = ['2026-06-01', '2026-05-01', '2025-06-01', '2021-06-01']
  assert.equal(priorPeriod(monthly, '2026-06-01', 'previous'), '2026-05-01')
  assert.equal(priorPeriod(monthly, '2026-06-01', '1y'), '2025-06-01')
  assert.equal(priorPeriod(monthly, '2026-06-01', '5y'), '2021-06-01')
  assert.equal(priorPeriod(monthly, '2026-05-01', '1y'), null)
  assert.equal(priorPeriod(['2026-10-16', '2025-10-17'], '2026-10-16', '1y'), '2025-10-17')
})

test('rankings order increases, declines and robust unusual changes without inventing missing priors', () => {
  const row = (country: string, value: number, percentile: number | null = null) => ({ meta: { id: country, country }, value, percentile })
  const current = [row('A', 110), row('B', 90), row('C', 101), row('D', 100.5), row('E', 300, 10)]
  const prior = [row('A', 100), row('B', 100), row('C', 100), row('D', 100)]
  assert.deepEqual(rankChanges(current, prior, 'increase').map(r => r.meta.country), ['A', 'C', 'D', 'B'])
  assert.deepEqual(rankChanges(current, prior, 'decline').map(r => r.meta.country), ['B', 'D', 'C', 'A'])
  assert.deepEqual(rankChanges(current, prior, 'unusual').map(r => r.meta.country).slice(0, 2), ['B', 'A'])
  assert.deepEqual(rankChanges(current, prior, 'level').map(r => r.meta.country)[0], 'E')
  assert.deepEqual(rankChanges(current, prior, 'tight').map(r => r.meta.country), ['E'])
  assert.equal(rankChanges(current, prior, 'level').find(r => r.meta.country === 'E')?.abs, null)
})
