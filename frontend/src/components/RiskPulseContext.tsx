import { Link } from 'react-router-dom'
import { useApi } from '../hooks/useApi'
import { riskRequest } from '../lib/riskIntel'
import { DataFreshness } from './DataFreshness'
type Row = Record<string, unknown>
const text = (v: unknown) => v == null ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v)
export function RiskPulseContext() {
  const result = useApi(
    signal => riskRequest<{
      has_positions: boolean;
      portfolio_error: string | null;
      exposure: Row | null;
      worst_scenario: Row | null;
      notes: Row[];
      quality: Row | null
    }>('signals', undefined, signal),
    []
  )
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-2">
    <h2 className="font-semibold">Portfolio risk context</h2>
    <DataFreshness sources={[
      'options',
      'cftc_cot'
    ]} />
    <Link
      className="text-accent-text"
      to="/risk"
    >Positioning, volatility & portfolio risk →</Link>
    {result.error ? <p role="alert">Risk context unavailable: {result.error}</p> : result.loading ? <p>Loading portfolio context…</p> : result.data ? <>
      <p>
        {result.data.portfolio_error || (result.data.has_positions ? 'Existing recorded CL/MCL positions · model estimates, read-only' : 'No active recorded positions.')}
      </p>
      {result.data.exposure && <p>Net CL-equivalent delta: {text(result.data.exposure.cl_delta)} · Worst standard scenario: {text(result.data.worst_scenario?.label)} · USD {text(result.data.worst_scenario?.pnl_usd)}</p>}
      <p className="text-muted">Coverage: {text(result.data.quality?.complete) === "true" ? "Complete" : "Partial or unavailable"} · stale positions: {text(result.data.quality?.stale)}</p>
      {result.data.notes.map(n => <p key={text(n.id)}>{text(n.title)}: {text(n.exposure)}</p>)}
    </> : null}
  </section>
}
