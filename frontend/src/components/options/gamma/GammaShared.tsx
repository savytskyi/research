import { isUnavailable, useOptions, type OptionsParams } from '../../../hooks/useOptions'
import { coverageState, fmtCoverage, SIGNED_HINT } from '../../../lib/optionsGamma'
import type { GammaCoverage, GammaQuality, GammaSeriesQuality, OptionsGammaResponses } from '../../../../shared/types/optionsGamma'
import { Help } from '../OptionsShared'

/** One /api/options/gamma-* endpoint; `data` is null while loading or when the options store is unavailable. */
export function useGammaQuery<E extends keyof OptionsGammaResponses>(endpoint: E, params: OptionsParams | null) {
  const query = useOptions(endpoint, params)
  const data = query.data && !isUnavailable(query.data) ? query.data as OptionsGammaResponses[E] : null
  const unavailable = query.data && isUnavailable(query.data) ? query.data.detail : null
  return { data, error: query.error ?? unavailable, loading: query.loading }
}

// Chart colors used by the gamma panels.
export const GRID = 'rgb(var(--color-edge))'
export const AXIS = { stroke: 'rgb(var(--color-line))', tick: { fill: 'rgb(var(--color-muted))', fontSize: 11 }, tickLine: false } as const
export const tooltipBox = 'min-w-56 rounded-lg border border-edge bg-ink/95 p-3 text-xs shadow-2xl backdrop-blur'
export const ROLL_COLOR = '#f5b942'

/** The subtle "?" beside every signed figure. */
export function SignedHint({ text = SIGNED_HINT }: { text?: string }) {
  return <Help text={text} />
}

/** "Signed GEX Proxy ?" label. */
export function SignedLabel({ children = 'Signed GEX Proxy', hint }: { children?: React.ReactNode; hint?: string }) {
  return <span className="inline-flex items-center">{children}<SignedHint text={hint} /></span>
}

export function TipRow({ label, value, tone }: { label: React.ReactNode; value: React.ReactNode; tone?: string }) {
  return <div className="flex items-center justify-between gap-5 py-0.5">
    <span className="text-muted">{label}</span><span className={`font-mono ${tone ?? 'text-foreground'}`}>{value}</span>
  </div>
}

/** Gamma / OI coverage line; amber with a warning when either is below 90%. */
export function CoverageLine({ coverage, label }: { coverage: GammaCoverage | null | undefined; label?: string }) {
  const state = coverageState(coverage)
  if (state.unknown) return null
  return <span
    className={`inline-flex flex-wrap items-center gap-x-2 text-[11px] ${state.poor ? 'text-amber' : 'text-muted'}`}
    title={coverage ? `${coverage.with_gamma ?? '—'} of ${coverage.contracts} option contracts have gamma, ${coverage.with_oi ?? '—'} have open interest` : undefined}
  >
    {label ? <span className="text-subtle">{label}</span> : null}
    <span>Gamma coverage: <span className="font-mono">{fmtCoverage(state.gamma)}</span></span>
    <span>OI coverage: <span className="font-mono">{fmtCoverage(state.oi)}</span></span>
    {state.poor ? <span className="font-semibold">· partial: totals understate exposure</span> : null}
  </span>
}

/** Warnings of a response, collapsed behind a count. */
export function QualityWarnings({ quality }: { quality: (Pick<GammaQuality | GammaSeriesQuality, 'warnings'> & { alerts?: string[] }) | null | undefined }) {
  const alerts = quality?.alerts ?? []
  const notes = (quality?.warnings ?? []).filter(item => !alerts.includes(item))
  if (!alerts.length && !notes.length) return null
  return <div className="space-y-1">
    {alerts.length ? <ul role="alert" className="space-y-0.5 rounded-md border border-negative/40 bg-negative/10 px-3 py-2 text-xs font-medium text-red-200">
      {alerts.map(item => <li key={item}>⚠ {item}</li>)}
    </ul> : null}
    {notes.length ? <details className="text-[11px] text-amber">
      <summary className="cursor-pointer">{notes.length} data-quality note{notes.length === 1 ? '' : 's'}</summary>
      <ul className="mt-1 list-disc space-y-0.5 pl-5 text-muted">{notes.map(item => <li key={item}>{item}</li>)}</ul>
    </details> : null}
  </div>
}

export function PanelNote({ children }: { children: React.ReactNode }) {
  return <p className="text-[11px] text-muted">{children}</p>
}

/** "No data" body that keeps the API's reason. */
export function NoGamma({ reason, label = 'No gamma data for this selection.' }: { reason?: string | null; label?: string }) {
  return <div className="flex min-h-40 flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-edge p-4 text-center text-sm text-muted">
    <p>{label}</p>{reason ? <p className="text-xs">{reason}</p> : null}
  </div>
}
