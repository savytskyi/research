/** Break comparison lines when either source has no common-month observation. */
export function comparisonGaps(points: Array<{ date: string; eia: number; other: number }>) {
  const output: Array<{ date: string; eia: number | null; other: number | null }> = []
  for (const point of points) {
    if (output.length) {
      const expected = new Date(output.at(-1)!.date)
      expected.setUTCMonth(expected.getUTCMonth() + 1)
      if (expected.toISOString().slice(0, 10) < point.date) output.push({ date: expected.toISOString().slice(0, 10), eia: null, other: null })
    }
    output.push(point)
  }
  return output
}
