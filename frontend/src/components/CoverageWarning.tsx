import type { JodiPoint } from '../../shared/types/data'

export function CoverageWarning({ point, unit = 'KBD' }: { point: JodiPoint; unit?: string }) {
  const percent = point.coverageRatio == null ? 'unknown' : `${(point.coverageRatio * 100).toFixed(0)}%`
  const absent = point.nonreportingCountries ? point.nonreportingCountries.split(',') : []
  const volume = point.volumeCoverageRatio == null ? 'unknown' : `${(point.volumeCoverageRatio * 100).toFixed(1)}%`
  return (
    <div className={`rounded-lg border px-4 py-3 text-sm ${point.complete ? 'border-positive/20 bg-positive/5 text-subtle' : 'border-amber/30 bg-amber/10 text-amber'}`}>
      <strong className="mr-2 uppercase tracking-wide">{point.complete ? 'Coverage check' : 'Warning: incomplete reporting'}</strong>
      {point.reportingCount}/{point.referenceCount} reference countries reported ({percent}; {volume} of their usual volume) for {point.period}.
      {!point.complete ? ' Treat the raw global total cautiously; the coverage-gated value is intentionally blank.' : ' The month passes the repository’s coverage gate.'}
      <span className="ml-2 text-xs opacity-80">Common-country MoM uses {point.commonCountryCount} countries.</span>
      {absent.length ? <span className="mt-1 block text-xs text-amber">Not a global total: excludes {absent.slice(
        0,
        8
      ).join(', ')}{absent.length > 8 ? ` +${absent.length - 8} more` : ''} (no report for over 12 months; about {Math.round(point.nonreportingVolume).toLocaleString()} {unit} at their last known level).</span> : null}
    </div>
  )
}
