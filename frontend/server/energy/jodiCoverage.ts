// Interactive mirror of the authoritative backend/common/jodi_coverage.py gate.
// Keep the chart on the already-loaded dataset. Both runtimes test the same fixtures.
export type JodiCoverage = {
  reportingCount: number
  referenceCount: number
  coverageRatio: number | null
  volumeCoverageRatio: number | null
  complete: boolean
  nonreportingVolume: number
  /** Comma-separated ISO2 codes, largest last known volume first. */
  nonreportingCountries: string
}

const WINDOW = 12

export function monthIndex(period: string) {
  return Number(period.slice(0, 4)) * 12 + Number(period.slice(5, 7)) - 1
}

function median(values: number[]) {
  if (!values.length) return null
  const sorted = [...values].sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2
}

/** months: period -> country -> value, for reported (numeric) values only. */
export function jodiCoverage(periods: string[], months: Map<string, Map<string, number>>, minCountRatio: number, minVolumeRatio: number): JodiCoverage[] {
  const monthNumbers = periods.map(monthIndex)
  const history = new Map<string, number[]>()
  let priorStart = 0
  return periods.map((period, index) => {
    const current = months.get(period) ?? new Map<string, number>()
    const month = monthNumbers[index]
    while (monthNumbers[priorStart] < month - WINDOW) priorStart += 1
    let referenceCount = current.size
    const priorValues = new Map<string, number[]>()
    for (let i = priorStart; i < index; i += 1) {
      const prior = months.get(periods[i])
      if (!prior) continue
      if (monthNumbers[i] > month - WINDOW) referenceCount = Math.max(referenceCount, prior.size)
      for (const [code, value] of prior) {
        const values = priorValues.get(code) ?? []
        values.push(Math.abs(value))
        priorValues.set(code, values)
      }
    }
    const coverageRatio = referenceCount ? current.size / referenceCount : null
    const members = new Set([...priorValues.keys(), ...current.keys()])
    let total = 0
    let present = 0
    for (const code of [...members].sort()) {
      const weight = median(priorValues.get(code) ?? []) ?? Math.abs(current.get(code)!)
      total += weight
      if (current.has(code)) present += weight
    }
    const volumeCoverageRatio = total > 0 ? present / total : coverageRatio
    const absent = [...history].filter(([code]) => !members.has(code))
      .map(([code, values]) => ({ code, volume: median(values)! }))
      .sort((a, b) => b.volume - a.volume || a.code.localeCompare(b.code))
    for (const [code, value] of current) {
      const values = history.get(code) ?? []
      values.push(Math.abs(value))
      if (values.length > WINDOW) values.shift()
      history.set(code, values)
    }
    return {
      reportingCount: current.size,
      referenceCount,
      coverageRatio,
      volumeCoverageRatio,
      complete: coverageRatio != null && coverageRatio >= minCountRatio && volumeCoverageRatio != null && volumeCoverageRatio >= minVolumeRatio,
      nonreportingVolume: absent.reduce((sum, item) => sum + item.volume, 0),
      nonreportingCountries: absent.map((item) => item.code).join(',')
    }
  })
}
