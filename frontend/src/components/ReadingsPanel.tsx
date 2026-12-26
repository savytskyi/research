import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { CALIBRATION_LABEL } from '../../shared/lib/intelligence'
import { TONE_CHIP, type Tone } from '../lib/marketPulse'
import type { Conclusion, ConclusionLayer, ConclusionReading, ConclusionTopic, Disagreement } from '../../shared/types/intelligence'

// Readings and disagreements. Shows the conclusions object built once per Market Pulse
// request: the same result on every page, never a page-specific recalculation.

const LAYER_LABEL: Record<ConclusionLayer, string> = {
  observation: 'Observation', anomaly: 'Anomaly', interpretation: 'Interpretation', candidate_signal: 'Candidate signal', risk_warning: 'Risk warning'
}
const READING_TONE: Record<ConclusionReading, Tone> = {
  bullish: 'positive', bearish: 'negative', mixed: 'warning', neutral: 'neutral', unknown: 'muted', not_directional: 'muted'
}

export function ReadingsTable({ conclusions, disagreements, highlight }: { conclusions: Conclusion[]; disagreements: Disagreement[]; highlight?: string }) {
  const interpretations = conclusions.filter(c => c.layer === 'interpretation')
  const others = conclusions.filter(c => c.layer !== 'interpretation')
  return (
    <div className="space-y-3 text-[11px]">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] text-left">
          <thead className="text-[10px] uppercase tracking-wider text-muted">
            <tr>
              <th className="py-1 pr-2">Reading</th>
              <th className="pr-2">Topic</th>
              <th className="pr-2">Result</th>
              <th className="pr-2">Window · data through</th>
              <th className="pr-2">Method</th>
              <th>Quality</th>
            </tr>
          </thead>
          <tbody>{interpretations.map(c => <ConclusionRow key={c.id} c={c} highlight={c.engine === highlight} />)}</tbody>
        </table>
      </div>
      {disagreements.length ? <div>
        <h3 className="mb-1 text-[10px] font-bold uppercase tracking-wider text-muted">Why readings differ</h3>
        <ul className="space-y-1.5">{disagreements.map(d => <li key={`${d.a}|${d.b}`} className="text-subtle">
          <span className={d.severity === 'opposite' ? 'text-negative' : 'text-amber'}>{d.severity === 'opposite' ? '▲ opposite' : '△ partial'}</span>{' '}
          {d.summary}
          <ul className="ml-4 list-disc text-muted">{d.reasons.map(r => <li key={r.kind}>{r.text}</li>)}</ul>
        </li>)}</ul>
        <p className="mt-1 text-muted">Differences are kept, not reconciled: each reading answers a different question.</p>
      </div> : <p className="text-muted">No disagreements between interpretations of the same topic.</p>}
      {others.length ? <div>
        <h3 className="mb-1 text-[10px] font-bold uppercase tracking-wider text-muted">Candidate signals and risk warnings (never votes)</h3>
        <ul className="space-y-0.5">{others.map(c => <li key={c.id} className="text-subtle">
          <span className="text-muted">{LAYER_LABEL[c.layer]} · {CALIBRATION_LABEL[c.method.calibration]} ·</span> <Link
            to={c.link}
            className="hover:text-accent-text"
          >
            {c.title}
          </Link>: {c.label}
        </li>)}</ul>
      </div> : null}
    </div>
  )
}

function ConclusionRow({ c, highlight }: { c: Conclusion; highlight: boolean }) {
  const evidence = [...c.supporting.slice(0, 3).map(s => `+ ${s}`), ...c.opposing.slice(0, 3).map(s => `− ${s}`)].join('\n')
  return (
    <tr className={`border-t border-edge align-top ${highlight ? 'bg-accent/5' : ''}`}>
      <td className="py-1 pr-2"><Link to={c.link} className="font-semibold text-foreground hover:text-accent-text" title={c.scope}>{c.title}</Link></td>
      <td className="pr-2 text-muted">{c.topic}</td>
      <td className="pr-2" title={evidence || 'No itemized supporting or opposing evidence'}>
        <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${TONE_CHIP[READING_TONE[c.reading]]}`}>
          {c.reading.replace(
            '_',
            ' '
          )}
        </span>
        {' '}
        <span className="text-subtle">{c.label}</span>
        {c.supporting.length || c.opposing.length ? <span className="ml-1 text-muted">({c.supporting.length} for · {c.opposing.length} against)</span> : null}
      </td>
      <td className="pr-2 text-muted">{c.window}{c.source.periodEnd ? ` · ${c.source.periodEnd}` : ''}</td>
      <td className="pr-2 text-muted" title={`${c.method.summary}\n${c.method.thresholds.join('\n')}`}>
        <span className={c.method.calibration === 'statistical' ? '' : 'text-amber'}>{CALIBRATION_LABEL[c.method.calibration]}</span>
      </td>
      <td className="text-muted" title={c.quality.notes.join('\n')}>{c.quality.status}{c.quality.confidence ? ` · ${c.quality.confidence}` : ''}</td>
    </tr>
  )
}

/** For pages other than Market Pulse: the shared readings for the topics this page is about. */
export function RelatedReadings({ topics, highlight }: { topics: ConclusionTopic[]; highlight: string }) {
  const intel = useApi(signal => api.intelligence(signal), [])
  if (intel.loading && !intel.data) return <p className="text-xs text-muted">Loading related readings…</p>
  if (intel.error || !intel.data) return <p className="text-xs text-amber">Related readings unavailable: {intel.error ?? 'no response'}</p>
  const wanted = new Set(topics)
  const conclusions = intel.data.conclusions.filter(c => wanted.has(c.topic) && c.layer === 'interpretation')
  return (
    <details className="rounded-xl border border-edge bg-panel px-4 py-3">
      <summary className="cursor-pointer text-xs font-semibold text-subtle">How this compares with the other readings <span className="font-normal text-muted">· same results as Market Pulse ({conclusions.length} readings)</span></summary>
      <div className="mt-3">
        <ReadingsTable
          conclusions={conclusions}
          disagreements={intel.data.disagreements.filter(d => wanted.has(d.topic))}
          highlight={highlight}
        />
      </div>
    </details>
  )
}
