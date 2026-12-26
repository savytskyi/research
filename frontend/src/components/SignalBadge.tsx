import { cachedJson } from '../lib/http.ts'
import { Link } from 'react-router-dom'
import type { SeriesDescription } from '../../shared/types/data'
import { movementLabel } from '../lib/signals'
import { useApi } from '../hooks/useApi'

/** Neutral movement badge; it never implies a bullish/bearish reading. */
export function MovementBadge({ description }: { description: SeriesDescription }) {
  return <span
    title="Latest change only. Market-state labels come from the Oil Market assessment."
    className="inline-flex rounded-md border border-line/30 bg-line/10 px-2.5 py-1 text-xs font-bold uppercase tracking-wide text-subtle"
  >
    {movementLabel(description)}
  </span>
}

type AssessmentLabels = {
  assessment_id: string; as_of: string
  series: Record<string, { dimension: string; direction: string; eligible: boolean; role: string; reason: string; title: string }>
}
const labels = cachedJson({ cache: 'no-store', failure: 'Assessment labels unavailable', ttlMs: 60_000, maxEntries: 1 })

export function loadAssessmentLabels(signal?: AbortSignal) {
  return labels<AssessmentLabels>('/api/oil-market/labels', signal)
}

/** The canonical assessment label for a source series, or nothing when the assessment does not use it. */
export function AssessmentBadge({ sourceSeriesId }: { sourceSeriesId?: string }) {
  const result = useApi(loadAssessmentLabels, [])
  const row = sourceSeriesId ? result.data?.series[sourceSeriesId] : undefined
  if (!row) return null
  const label = row.eligible ? row.direction : row.role === 'vote' ? 'not eligible' : 'context'
  const tone = row.eligible && row.direction === 'bullish' ? 'positive' : row.eligible && row.direction === 'bearish' ? 'negative' : 'neutral'
  return <Link
    to="/oil-market"
    title={`${row.title}: ${row.reason} (assessment ${result.data?.as_of})`}
  >
    <LabelBadge
      label={`Assessment · ${row.dimension}: ${label}`}
      tone={tone}
    />
  </Link>
}

export function LabelBadge({ label, tone = 'neutral' }: { label: string; tone?: 'positive' | 'negative' | 'warning' | 'neutral' }) {
  const colors = {
    positive: 'border-positive/30 bg-positive/10 text-positive',
    negative: 'border-negative/30 bg-negative/10 text-negative',
    warning: 'border-amber/30 bg-amber/10 text-amber',
    neutral: 'border-line/30 bg-line/10 text-subtle'
  }
  return <span className={`inline-flex rounded-md border px-2 py-1 text-[11px] font-bold uppercase tracking-wide ${colors[tone]}`}>{label}</span>
}
