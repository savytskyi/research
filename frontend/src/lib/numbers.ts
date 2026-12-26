// Number text shared by the pages. Each function has one rule for decimals, grouping and sign; a unit or the text for a
// missing value is an argument. Formats that depend on the unit stay with their subject (inventoryIntel, supplyDemand).

export type Reading = number | null | undefined

const DASH = '—'
const known = (value: Reading): value is number => value != null && Number.isFinite(value)

/** Up to `digits` decimals, grouped for the reader's locale. */
export const localNumber = (value: Reading, digits = 2, missing = DASH) =>
  known(value) ? value.toLocaleString(undefined, { maximumFractionDigits: digits }) : missing

/** Exactly `digits` decimals with US grouping. */
export const grouped = (value: Reading, digits = 0, unit = '') => known(value)
  ? `${value.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}${unit}` : DASH

/** Exactly `digits` decimals without grouping. */
export const fixed = (value: Reading, digits = 2, missing = DASH) => known(value) ? value.toFixed(digits) : missing

/** A value already in percent. */
export const percent = (value: Reading, digits = 1) => known(value) ? `${value.toFixed(digits)}%` : DASH

/** A fraction shown in percent. */
export const share = (value: Reading, digits = 1, missing = DASH) => known(value) ? `${(value * 100).toFixed(digits)}%` : missing

/** A level that can be negative, with a true minus sign. */
export const level = (value: Reading, digits = 1) => known(value) ? `${value < 0 ? '−' : ''}${Math.abs(value).toFixed(digits)}` : DASH

/** A change: plus or a true minus sign, neither at zero. */
export const signed = (value: Reading, digits = 2, unit = '') =>
  known(value) ? `${value > 0 ? '+' : value < 0 ? '−' : ''}${Math.abs(value).toFixed(digits)}${unit}` : DASH

/** A change with US grouping. */
export const signedGrouped = (value: Reading, digits = 0, unit = '') =>
  known(value) ? `${value > 0 ? '+' : value < 0 ? '−' : ''}${grouped(Math.abs(value), digits, unit)}` : DASH

export const pValue = (value: Reading, missing = DASH) => known(value) ? value < 0.001 ? '<0.001' : value.toFixed(3) : missing

/** Short notation such as 1.25M, in the reader's locale. */
export const compactFormat = new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 2 })
