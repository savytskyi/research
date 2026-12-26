type Cell = string | number | null | undefined

/** Missing values stay last in both sort directions. */
export function compareTableValues(left: Cell, right: Cell, ascending: boolean) {
  if (left == null || right == null) return Number(left == null) - Number(right == null)
  const order = typeof left === 'number' && typeof right === 'number' ? left - right : String(left).localeCompare(String(right))
  return ascending ? order : -order
}
