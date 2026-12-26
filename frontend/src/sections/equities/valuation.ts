import type { SeriesDataset } from '@savytskyi/charts/core/types'
import type { ResearchPeriod, ValuationHistory, ValuationPoint } from './data.ts'

const reasons: Record<string, string> = {
  company_not_collected: 'SEC statements have not been collected for this company.',
  multiple_share_classes: 'The issuer lists several securities, so one price cannot value all shares.',
  split_history_unavailable: 'No verified stock split history is available, so shares and prices cannot be matched.',
  split_basis_unverified: 'The split basis of the price or share count could not be verified.',
  price_history_unavailable: 'No daily close is archived for these dates.',
  no_public_statement: 'No statement was public by this close.',
  statement_outdated: 'The latest statement known at this close was more than 200 days old.',
  original_values_unavailable: 'SEC data does not hold the originally filed values for this period.',
  later_statement_already_public: 'A later statement was already public at this close.',
  shares_not_reported: 'The statement known at this close has no usable share count.',
  trailing_year_incomplete: 'Four consecutive quarters were not public at this close.',
  minority_interest_unresolved: 'The statement tags only profit including minority interests, so the shareholders’ part is unknown.',
  input_not_reported: 'A required amount is missing from the statements.',
  not_positive: 'The multiple has no meaning for a loss or a negative balance.',
  dividend_history_unverified: 'No complete issuer dividend history covers the preceding year.',
}

export function unavailableText(code: string | null | undefined) {
  return code ? reasons[code] ?? 'Unavailable.' : undefined
}

/** A period's multiple at the first close after its filing, or why there is none. */
export function filingRatio(row: ResearchPeriod, key: string) {
  const valuation = row.filing_valuation
  const value = valuation?.[key as keyof ValuationPoint]
  return typeof value === 'number' ? { value } :
    { value: null, reason: unavailableText(valuation?.reason ?? valuation?.reasons?.[key]) }
}

/** Explains a blank or derived amount in the statement tables. */
export function statementNote(row: ResearchPeriod, key: string) {
  if (key === 'eps' && row.estimated_eps) return 'Derived from inferred diluted weighted shares'
  if (key === 'net_income' && row.metrics.net_income == null && row.metrics.profit_including_minorities != null) {
    return unavailableText('minority_interest_unresolved')
  }
  return undefined
}

export function dailyRatios(history: ValuationHistory, key: string, label: string, unit: string): SeriesDataset {
  const scale = key === 'market_cap' ? 1e9 : 1
  return {
    kind: 'series',
    meta: { id: `valuation:${key}`, title: label, source: 'SEC and market archive', unit, frequency: 'daily',
      calendar: 'trading', timeBasis: 'period' },
    time: history.points.map(point => Date.parse(point.date!)),
    value: history.points.map(point => {
      const value = point[key as keyof ValuationPoint]
      return typeof value === 'number' ? value / scale : null
    }),
  }
}

/** Reasons for the missing days of one metric, most frequent first. */
export function missingDays(history: ValuationHistory, key: string) {
  const counts = new Map<string, number>()
  for (const point of history.points) {
    const reason = point.reasons?.[key]
    if (reason) counts.set(reason, (counts.get(reason) ?? 0) + 1)
  }
  return [...counts].sort((a, b) => b[1] - a[1]).map(([reason, days]) => ({ days, text: unavailableText(reason)! }))
}
