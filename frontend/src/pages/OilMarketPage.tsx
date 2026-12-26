import { fetchJson } from '../lib/http.ts'
import { useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import type { EnergyHistory } from '../../shared/types/energy'
import { useApi } from '../hooks/useApi'
import { energyApi } from '../lib/energy'
import { withBase } from '../lib/basePath'
import { EnergyHistoryChart } from '../components/EnergyHistoryChart'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { DataFreshness } from '../components/DataFreshness'
import { localNumber, type Reading } from '../lib/numbers.ts'

type Evidence = {
  id: string;
  title: string;
  source: string;
  country?: string;
  unit: string;
  frequency: string;
  period?: string
  current: number | null;
  recent_change: number | null;
  recent_pct?: number | null;
  percentile: number | null
  percentile_basis?: string;
  percentile_sample?: number;
  freshness: string;
  age_days?: number;
  stale_after_days?: number
  coverage: number;
  history_first?: string;
  history_count: number;
  eligible: boolean;
  direction: string
  family: string;
  reason: string;
  calculation?: string;
  chart: string;
  input_sha256?: string;
  input_key?: string;
  denominator_id?: string;
  reported_period?: string;
  revision_id?: number
  cohort_coverage?: number;
  matched_members?: number;
  expected_members?: number;
  countries?: string[];
  conversion?: string;
  definition?: string;
  partial_cohort?: boolean
  sync_status: string;
  cached_fallback?: boolean;
  trend_conflict?: boolean;
  role: string
}
type Dimension = {
  direction: string;
  state: string;
  confidence: string;
  completeness: number;
  eligible_families: number;
  coverage_scope?: string;
  eligible_inputs?: number;
  expected_inputs?: number
  additional_evidence?: Evidence[];
  additional_evidence_count?: number;
  additional_evidence_key?: string
  expected_families: number;
  conflicts?: Array<{
    kind: string;
    input?: string;
    detail?: string
  }>;
  contradictory?: string[];
  family_votes: Record<string, string>;
  evidence: Evidence[]
}
type StateEvidence = {
  id: string; title: string; source: string; current: number | null; unit: string; period: string | null; age_days: number | null; stale_after_days: number
  freshness: string; role: string; label: string | null; direction: string; eligible: boolean; reason: string; observed_at?: string | null; note?: string
  percentile?: number | null; percentile_sample?: number; changes?: Record<string, { change: number | null; comparable: boolean; reason?: string | null }>
  change_20d?: number | null; change_20d_pct?: number | null; recent_change?: number | null; recent_pct?: number | null; distance_pct?: number | null
  since_settlement?: number | null; input_key?: string; chart?: string
}
type MarketState = {
  name: string; title: string; kind: 'market_state'; regime: string | null; regime_label: string; direction: string; state: string; confidence: string
  confidence_reasons: string[]; basis: string; drivers: string[]; evidence: StateEvidence[]; important_changes: Array<{ evidence?: string; text: string }>
  missing_evidence: Array<{ evidence: string; reason: string }>; coverage_scope: string; limitations: string[]
  freshness: { as_of: string; status: string; latest_observation: string | null; latest_timestamp: string | null; age_days: number | null }
}
type Supplemental = {
  source: string;
  freshness: string;
  period?: string;
  release?: string;
  age_days?: number;
  current?: number;
  unit?: string;
  state?: string;
  note: string;
  chart: string;
  observations?: unknown;
  supporting?: string;
  contradictory?: string;
  input_key?: string
}
type Assessment = {
  forecast_analysis?: unknown;
  input_policy_key?: string;
  input_manifest?: unknown;
  input_count?: number;
  rules?: unknown;
  assessment_id: string;
  previous_assessment_id: string | null;
  as_of: string;
  methodology_version: string
  dimensions: Record<string, Dimension>;
  overall: Omit<Dimension, 'evidence'>
  market_confirmation: Dimension & { relationship: string; derived_from?: string[] };
  supplemental: Supplemental[]
  changes: Array<{ dimension: string; input?: string; before: unknown; after: unknown; revision_changed?: boolean }>
  limitations: string[];
  errors: Array<{ id: string; error: string }>
  audit: {
    catalog_published_at: string;
    note: string;
    sources: Array<{
      source: string;
      series: number;
      freshness: Record<string, number>;
      first: string;
      latest: string;
      failed_sync: number;
      usable_recent?: number;
      verified_series?: number;
      null_or_invalid_observations?: number;
      missing_history_slots?: number;
      completeness?: Record<string, number>
    }>;
    datasets?: unknown[];
    trade_datasets?: unknown[];
    auxiliary_datasets?: unknown[];
    audited_series?: number
  }
}
type Historical = { assessment_id: string; as_of: string; direction: string; confidence: string;
  availability?: 'point_in_time' | 'look_ahead' | 'unverified' }

const availabilityLabel = {
  point_in_time: 'Point-in-time verified',
  look_ahead: 'Confirmed look-ahead',
  unverified: 'Historical availability unverified',
}
async function load<T>(path: string, signal?: AbortSignal): Promise<T> {
  return fetchJson(path, { signal, cache: 'no-store' , failure: 'Assessment unavailable. Run assessment/prepare.py or sync_all.py.' })
}
const numeric = (value: Reading) => localNumber(value, 2, 'Unavailable')
const inputKey = (row: Evidence) => row.input_key || (row.source === 'Pricing' ? `pricing/${row.id}` : row.id)
const contextInputKey = (item: Supplemental) => item.input_key || (['STEO', 'OPEC'].includes(item.source) ? item.source.toLowerCase() : null)
const evidenceLink = (row: Evidence, assessmentId: string) => row.chart.startsWith('/oil-market/evidence/') ? `${row.chart}?assessment=${assessmentId}` : row.chart
const panel = 'rounded-xl border border-edge bg-panel p-5 space-y-3'
const FUNDAMENTAL = ['supply', 'demand', 'inventories', 'physical', 'positioning']
const MARKET_STATE = ['curve', 'products', 'options', 'volatility', 'macro']
const isMarketState = (value: unknown): value is MarketState => (value as MarketState | undefined)?.kind === 'market_state'
function StateDetail({ row }: { row: StateEvidence }) {
  const parts: string[] = []
  if (row.percentile != null) parts.push(`percentile ${numeric(row.percentile)} (n=${row.percentile_sample ?? 0})`)
  for (const [window, change] of Object.entries(row.changes || {}).sort(([a], [b]) => parseInt(a) - parseInt(b))) parts.push(`${window} ${change.comparable ? numeric(change.change) : 'n/a'}`)
  if (row.since_settlement != null) parts.push(`since settlement ${numeric(row.since_settlement)}`)
  if (row.change_20d != null) parts.push(`20-session ${numeric(row.change_20d)}${row.change_20d_pct != null ? ` (${numeric(row.change_20d_pct)}%)` : ''}`)
  if (row.recent_change != null) parts.push(`recent ${numeric(row.recent_change)}${row.recent_pct != null ? ` (${numeric(row.recent_pct)}%)` : ''}`)
  if (row.distance_pct != null) parts.push(`${numeric(row.distance_pct)}% from futures`)
  return <>{parts.join(' · ') || '—'}{row.note && <p className="text-muted">{row.note}</p>}</>
}
function MarketStateSection({ dimension, assessmentId }: { dimension: MarketState; assessmentId: string }) {
  const tone = dimension.regime == null ? 'text-muted' : dimension.direction === 'bullish' ? 'text-emerald-300' : dimension.direction === 'bearish' ? 'text-rose-300' : 'text-muted'
  return <section className={panel} aria-labelledby={`state-${dimension.name}`}>
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h3
        id={`state-${dimension.name}`}
        className="text-lg font-semibold"
      >
        {dimension.title}
      </h3>
      <p className="text-xs text-muted">Freshness {dimension.freshness.status} · latest {dimension.freshness.latest_timestamp || dimension.freshness.latest_observation || '—'}{dimension.freshness.age_days != null ? ` · ${dimension.freshness.age_days} ${dimension.freshness.age_days === 1 ? 'day' : 'days'} old` : ''}</p>
    </div>
    <p><strong className={tone}>
      {dimension.regime_label}
    </strong> · {dimension.direction === 'not_directional' ? 'regime only, no direction' : dimension.direction} · {dimension.confidence} confidence</p>
    <p className="text-sm">{dimension.basis}</p>
    {dimension.confidence_reasons.length > 0 && <p className="text-xs text-amber-300">Confidence limited by: {dimension.confidence_reasons.join('; ')}</p>}
    <div className="overflow-x-auto">
      <table className="w-full text-left text-xs">
        <thead className="text-muted">
          <tr>
            {[
              'Observation',
              'Current',
              'Classification',
              'Freshness',
              'Detail'
            ].map(label => <th
              key={label}
              className="p-2"
            >
              {label}
            </th>)}
          </tr>
        </thead>
        <tbody>
          {dimension.evidence.map(row => <tr
            key={row.id}
            className="border-t border-edge align-top"
          >
      <td className="p-2">
              {row.chart ? <Link
                className="text-accent-text underline"
                to={row.chart.startsWith('/oil-market/evidence/') ? `${row.chart}?assessment=${assessmentId}` : row.chart}
              >
                {row.title}
              </Link> : row.title}
              <p className="text-muted">
                {row.source}
              </p>
              {dimension.drivers.includes(row.id) && <p className="text-emerald-300">Caused the classification</p>}
            </td>
      <td className="p-2">{numeric(row.current)} {row.current != null ? row.unit : ''}</td>
      <td className="p-2">
              {row.label || '—'}
              <p className="text-muted">
                {row.role === 'classification' || row.role === 'vote' ? (row.eligible ? 'Eligible' : 'Excluded') : row.role === 'directional_skew' ? 'Separate directional evidence' : 'Supporting context'}
              </p>
              {!row.eligible && row.reason && row.reason !== 'Rule applied' && <p className="text-muted">
                {row.reason}
              </p>}
            </td>
      <td className="p-2">
              {row.freshness}
              {row.period ? ` · ${row.period}` : ''}
              {row.age_days != null ? ` · ${row.age_days}d` : ''}
              <p className="text-muted">Limit {row.stale_after_days}d{row.observed_at ? ` · ${row.observed_at}` : ''}</p>
            </td>
      <td className="p-2">
              <StateDetail row={row} />
              {row.input_key && <a
                className="block text-accent-text underline"
                href={withBase(`/api/oil-market/input?assessment=${assessmentId}&series=${encodeURIComponent(row.input_key)}`)}
                target="_blank"
                rel="noreferrer"
              >Frozen input</a>}
            </td>
    </tr>)}
        </tbody>
      </table>
    </div>
    <div className="grid gap-4 md:grid-cols-2 text-sm">
      <div>
        <h4 className="font-semibold">Important changes</h4>
        {dimension.important_changes.length ? <ul className="list-disc pl-5 space-y-1">
          {dimension.important_changes.map((change, index) => <li key={index}>
            {change.text}
          </li>)}
        </ul> : <p className="text-muted">None above the saved thresholds.</p>}
      </div>
      <div>
        <h4 className="font-semibold">Missing evidence</h4>
        {dimension.missing_evidence.length ? <ul className="list-disc pl-5 space-y-1 text-amber-200">
          {dimension.missing_evidence.map((item, index) => <li key={index}><strong>
            {item.evidence}
          </strong>: {item.reason}</li>)}
        </ul> : <p className="text-muted">None.</p>}
      </div>
    </div>
    <details className="text-xs">
      <summary className="cursor-pointer">Scope and limitations</summary>
      <p>
        {dimension.coverage_scope}
      </p>
      <ul className="list-disc pl-5">
        {dimension.limitations.map(item => <li key={item}>
          {item}
        </li>)}
      </ul>
    </details>
  </section>
}
function Direction({ value }: { value: string }) {
  return <strong className={value === 'bullish' ? 'text-emerald-300' : value === 'bearish' ? 'text-rose-300' : 'text-foreground'}>{value}</strong>
}
function Observations({ rows, assessmentId }: { rows: Evidence[]; assessmentId: string }) {
  const [offset, setOffset] = useState(0)
  const [query, setQuery] = useState('')
  const filtered = rows.filter(row => `${row.title} ${row.source} ${row.country || ''}`.toLowerCase().includes(query.toLowerCase()))
  return <div>
    <label className="text-xs">Filter observations <input
      className="ml-2 rounded border border-edge bg-ink p-2"
      value={query}
      onChange={event => {
        setQuery(event.target.value)
        setOffset(0)
      }}
    /></label>
    <p className="text-xs text-muted">{filtered.length} observations · showing {Math.min(
      offset + 1,
      filtered.length
    )}–{Math.min(
      offset + 25,
      filtered.length
    )}</p>
    <div className="overflow-x-auto">
      <table className="w-full text-left text-xs">
        <thead className="text-muted">
          <tr>
            {[
              'Observation',
              'Current',
              'Recent change',
              'Historical percentile',
              'Freshness / completeness',
              'Rule result'
            ].map(label => <th
              key={label}
              className="p-2"
            >
              {label}
            </th>)}
          </tr>
        </thead>
        <tbody>
          {filtered.slice(
            offset,
            offset + 25
          ).map(row => <tr
            key={row.id}
            className="border-t border-edge align-top"
          >
    <td className="p-2">
              {row.id.startsWith('missing-') ? <span>
                {row.title}
              </span> : <Link
                className="text-accent-text underline"
                to={evidenceLink(
                  row,
                  assessmentId
                )}
              >
                {row.title}
              </Link>}
              <p>{row.source} {row.country} · {row.family}</p>
              <p className="text-muted">{row.period || 'No numeric data'} · {row.frequency}{row.frequency === 'monthly' ? ' · delayed evidence' : ''}</p>
              {row.reported_period && row.reported_period !== row.period && <p className="text-amber-300">Latest reported period {row.reported_period} is missing a usable value</p>}
            </td>
    <td className="p-2">{numeric(row.current)} {row.unit}</td>
    <td className="p-2">{numeric(row.recent_change)} {row.unit}<p className="text-muted">{numeric(row.recent_pct)}%</p>{row.trend_conflict && <p className="text-amber-300">Recent change opposes the historical level signal</p>}</td>
    <td className="p-2">
              {row.percentile == null ? 'Unavailable' : `${numeric(row.percentile)} / 100`}
              <p className="text-muted">{row.percentile_basis} · n={row.percentile_sample ?? 0}</p>
            </td>
    <td className="p-2">{row.freshness} · {row.age_days ?? '—'} days old<p>{numeric(row.coverage * 100)}% recent slots</p><p className="text-muted">Limit {row.stale_after_days ?? '—'} days · sync {row.sync_status}{row.cached_fallback ? ' · retained cache' : ''}</p></td>
    <td className="p-2">
              <Direction value={row.direction} />
              <p>
                {row.eligible ? 'Eligible vote' : row.role === 'context' ? 'Context' : 'Excluded'}
              </p>
              <p className="text-muted">
                {row.reason}
              </p>
              <details className="mt-2">
                <summary className="cursor-pointer">Calculation & provenance</summary>
                <p>
                  {row.calculation}
                </p>
                <p>
                  {row.definition}
                </p>
                {row.conversion && <p>
                  {row.conversion}
                </p>}
                {row.cohort_coverage != null && <p>Matched countries: {row.matched_members}/{row.expected_members} ({numeric(row.cohort_coverage * 100)}%); {row.countries?.join(', ')}. Coverage below 75% blocks voting; partial coverage lowers confidence.</p>}
                <p>History: {row.history_first || '—'} · {row.history_count} numeric observations</p>
                <p>Revision: {row.revision_id ?? '—'}</p>
                <p className="break-all">Input hash: {row.input_sha256 || '—'}</p>
                {row.input_sha256 && !row.id.startsWith('missing-') && <a
                  className="text-accent-text underline"
                  href={withBase(`/api/oil-market/input?assessment=${assessmentId}&series=${encodeURIComponent(inputKey(row))}`)}
                  target="_blank"
                  rel="noreferrer"
                >Frozen observations JSON</a>}
                {row.denominator_id && <a
                  className="block text-accent-text underline"
                  href={withBase(`/api/oil-market/input?assessment=${assessmentId}&series=${row.denominator_id}`)}
                  target="_blank"
                  rel="noreferrer"
                >Frozen open-interest denominator</a>}
              </details>
            </td>
  </tr>)}
        </tbody>
      </table>
    </div>
    <div className="flex gap-3 text-xs">
      <button
        disabled={offset === 0}
        onClick={() => setOffset(Math.max(
          0,
          offset - 25
        ))}
      >Previous</button>
      <button
        disabled={offset + 25 >= filtered.length}
        onClick={() => setOffset(offset + 25)}
      >Next</button>
    </div>
  </div>
}
function AdditionalEvidence({ dimension, assessmentId, count }: { dimension: string; assessmentId: string; count: number }) {
  const [open, setOpen] = useState(false)
  const [offset, setOffset] = useState(0)
  const [query, setQuery] = useState('')
  const result = useApi(
    signal => open ? load<{
      rows: Evidence[];
      total: number
    }>(`/api/oil-market/evidence?assessment=${assessmentId}&dimension=${dimension}&offset=${offset}&q=${encodeURIComponent(query)}`, signal) : Promise.resolve({
      rows: [],
      total: count
    }),
    [
      open,
      assessmentId,
      dimension,
      offset,
      query,
      count
    ]
  )
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer">All underlying reporters and contextual observations ({count})</summary>
    {open && <div className="space-y-2">
      <label>Search country, product, source or scope <input
        className="ml-2 rounded border border-edge bg-ink p-2"
        value={query}
        onChange={event => {
          setQuery(event.target.value)
          setOffset(0)
        }}
      /></label>
      {result.loading ? <p>Loading observations…</p> : result.error ? <p>
        {result.error}
      </p> : <><p>{result.data?.total} matches · page {Math.floor(offset / 25) + 1}</p><Observations
        key={`${offset}/${query}`}
        rows={result.data?.rows || []}
        assessmentId={assessmentId}
      /><button
        disabled={offset === 0}
        onClick={() => setOffset(Math.max(
          0,
          offset - 25
        ))}
      >Previous page</button> · <button
        disabled={offset + 25 >= (result.data?.total || 0)}
        onClick={() => setOffset(offset + 25)}
      >Next page</button></>}
    </div>}
  </details>
}
export function OilMarketPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const selected = searchParams.get('assessment') || ''
  const history = useApi(signal => load<Historical[]>('/api/oil-market?history=1', signal))
  const assessment = useApi(signal => load<Assessment>(`/api/oil-market${selected ? `?id=${selected}` : ''}`, signal), [selected])
  return <div className="space-y-5 p-4 lg:p-7">
    <header className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 className="text-page font-semibold">Oil Market Overview</h1>
        {assessment.data && <p className="text-muted">
          Prepared assessment · {assessment.data.as_of} · {assessment.data.methodology_version}
        </p>}
      </div>
      <Link to="/model/features" className="text-sm font-semibold text-accent-text underline">
        View current Oil Fundamentals Score
      </Link>
    </header>
    {assessment.loading ? <LoadingState /> : assessment.error || !assessment.data
      ? <ErrorState message={assessment.error || 'Assessment missing'} />
      : <AssessmentDetail data={assessment.data} selected={selected} history={history} setSearchParams={setSearchParams} />}
  </div>
}

function AssessmentDetail({ data, selected, history, setSearchParams }: {
  data: Assessment
  selected: string
  history: ReturnType<typeof useApi<Historical[]>>
  setSearchParams: ReturnType<typeof useSearchParams>[1]
}) {
  const availability = history.data?.find(item => item.assessment_id === data.assessment_id)?.availability ?? 'unverified'
  const fundamentals = Object.entries(data.dimensions).filter(([, detail]) => !isMarketState(detail))
  const allEligible = fundamentals.flatMap(([, detail]) => detail.evidence).filter(row => row.eligible)
  const opposingDirections = allEligible.some(row => row.direction === 'bullish') && allEligible.some(row => row.direction === 'bearish')
  const conflicts = fundamentals.flatMap(([dimension, detail]) => detail.evidence.filter(row => row.eligible &&
    (row.trend_conflict || detail.contradictory?.includes(row.id) || (opposingDirections && row.direction !== 'neutral'))).map(row => ({ dimension, row })))

  return <div className="space-y-5">
    {!selected && data.as_of < new Date().toISOString().slice(
      0,
      10
    ) && <p className="rounded border border-amber-600 p-3 text-amber-300">This assessment has not been prepared for today. All freshness labels and directions below refer to {data.as_of}; run sync to prepare a current assessment.</p>}
    {selected && availability !== 'point_in_time' && <p className="rounded border border-amber-600 p-3 text-amber-300">
      {availabilityLabel[availability]}. This saved assessment is available as retrospective context.
    </p>}
    <section className={panel}>
      <h2 className="text-lg font-semibold">Overall evidence summary</h2>
      <DataFreshness sources={[
        'eia_weekly',
        'pricing',
        'cftc_cot',
        'steo',
        'jodi',
        'opec'
      ]} />
      <p><Direction value={data.overall.direction} /> · {data.overall.state} · {data.overall.confidence} confidence</p>
      <p className="text-sm">Freshness labels describe the saved assessment date. Fundamental supply, demand and inventories determine this
        assessment. Physical indicators and positioning are separate views; market spreads provide separate
        confirmation. Confidence describes completeness of the selected evidence families, not global market coverage.
        Non-energy chart pages show their latest data; frozen JSON links preserve the selected assessment's exact source observations.</p>
      <p className="text-sm">{data.overall.eligible_families}/{data.overall.expected_families} fundamental dimensions have sufficient evidence.</p>
      <label className="block text-sm">Assessment history <select
        className="ml-3 rounded border border-edge bg-ink p-2"
        value={selected}
        onChange={event => setSearchParams(event.target.value ? { assessment: event.target.value } : {})}
      >
        <option value="">Latest</option>
        {history.data?.map(item => <option
          key={item.assessment_id}
          value={item.assessment_id}
        >{item.as_of} · {item.direction} · {availabilityLabel[item.availability ?? 'unverified']} · {item.assessment_id.slice(
          0,
          8
        )}</option>)}
      </select></label>
      {history.error && <p className="text-amber-300">
        {history.error}
      </p>}
      <p className="text-xs text-muted break-all">Assessment ID: {data.assessment_id}</p>
      <a
        className="text-accent-text underline text-sm"
        href={withBase(`/api/oil-market?id=${data.assessment_id}`)}
        target="_blank"
        rel="noreferrer"
      >Full saved assessment and provenance</a>
      {data.input_manifest != null && <a
        className="block text-accent-text underline text-sm"
        href={withBase(`/api/oil-market/input?assessment=${data.assessment_id}&series=manifest`)}
        target="_blank"
        rel="noreferrer"
      >Complete frozen input manifest ({data.input_count} references)</a>}
    </section>
    {FUNDAMENTAL.map(name => {
      const dimension = data.dimensions[name]
      return <section
        key={name}
        className={panel}
      >
        <h2 className="text-lg font-semibold capitalize">{name === 'physical' ? 'Physical market' : name} assessment</h2>
        <p><Direction value={dimension.direction} /> · {dimension.state} · {dimension.confidence} confidence · {dimension.eligible_families}/{dimension.expected_families} eligible families</p>
        <p className="text-xs text-muted">Scope: {dimension.coverage_scope || 'See saved methodology'} · {dimension.eligible_inputs ?? '—'}/{dimension.expected_inputs ?? '—'} eligible voting inputs</p>
        <p className="text-xs text-muted">Family votes: {Object.entries(dimension.family_votes).map(([family, vote]) => `${family}: ${vote}`).join(' · ') || 'None'}</p>
        {dimension.conflicts?.map((conflict, index) => <p
          key={index}
          className="text-sm text-amber-300"
        >
          {conflict.detail || conflict.kind}
        </p>)}
        <Observations
          key={`${data.assessment_id}/${name}`}
          rows={dimension.evidence}
          assessmentId={data.assessment_id}
        />
        {(dimension.additional_evidence_key || dimension.additional_evidence?.length) && <AdditionalEvidence
          key={`${data.assessment_id}/${name}`}
          dimension={name}
          assessmentId={data.assessment_id}
          count={dimension.additional_evidence_count ?? dimension.additional_evidence?.length ?? 0}
        />}
      </section>
    })}
    {MARKET_STATE.some(name => isMarketState(data.dimensions[name])) && <div className="space-y-3">
      <h2 className="text-xl font-semibold">Market state</h2>
      <p className="text-sm text-muted">Curve, products, options, volatility and macro are separate, explainable dimensions. They are not combined into one
        score and never change the fundamental votes. Curve and products form the market confirmation; options, volatility and macro describe regimes only.</p>
      {MARKET_STATE.map(name => {
        const dimension = data.dimensions[name]
        return isMarketState(dimension) ? <MarketStateSection
          key={name}
          dimension={dimension}
          assessmentId={data.assessment_id}
        /> : null
      })}
    </div>}
    <section className={panel}>
      <h2 className="text-lg font-semibold">Conflicting signals</h2>
      {conflicts.length ? <ul className="list-disc pl-5 text-sm space-y-2">
        {conflicts.map(({ dimension, row }) => <li key={`${dimension}/${row.id}`}><Link
          className="text-accent-text underline"
          to={evidenceLink(
            row,
            data.assessment_id
          )}
        >
          {row.title}
        </Link>: <Direction value={row.direction} /> ({dimension}){row.trend_conflict ? '; recent change opposes the historical level signal' : ''}.</li>)}
      </ul> : <p>No eligible directional observations. Neutral can reflect insufficient evidence or values below thresholds.</p>}
      <p className="text-sm">Market confirmation: {data.market_confirmation.relationship}. <Direction value={data.market_confirmation.direction} /> · {data.market_confirmation.confidence} confidence{data.market_confirmation.derived_from ? ` · derived from the ${data.market_confirmation.derived_from.join(' and ')} dimensions (family votes: ${Object.entries(data.market_confirmation.family_votes).map(([family, vote]) => `${family} ${vote}`).join(', ') || 'none'})` : ''}.</p>
      {data.market_confirmation.evidence.length > 0 && <Observations
        rows={data.market_confirmation.evidence}
        assessmentId={data.assessment_id}
      />}
    </section>
    <section className={panel}>
      <h2 className="text-lg font-semibold">Forecasts, trade, shipping, weather and aviation context</h2>
      {data.forecast_analysis != null && <details>
        <summary>Aligned forecast revisions, implied balances and source disagreements</summary>
        <pre className="overflow-x-auto text-xs">
          {JSON.stringify(
            data.forecast_analysis,
            null,
            2
          )}
        </pre>
      </details>}
      <p className="text-sm text-muted">These observations provide context without asserting causal barrel impacts.</p>
      {data.supplemental.map(item => <div
        key={item.source}
        className="border-t border-edge pt-3 text-sm"
      ><Link
        className="text-accent-text underline"
        to={item.chart}
      >
          {item.source}
        </Link> · {item.freshness}{item.release ? ` · released ${item.release}` : ''}{item.age_days != null ? ` · ${item.age_days} days old` : ''}{item.current != null ? ` · ${numeric(item.current)} ${item.unit}` : ''}{item.state ? ` · ${item.state}` : ''}<p>
          {item.note}
        </p>{contextInputKey(item) && <a
          className="text-accent-text underline"
          href={withBase(`/api/oil-market/input?assessment=${data.assessment_id}&series=${encodeURIComponent(contextInputKey(item)!)}`)}
          target="_blank"
          rel="noreferrer"
        >Frozen source observations</a>}{item.supporting && <details>
          <summary>Supporting context</summary>
          <p>
            {item.supporting}
          </p>
        </details>}{item.contradictory && <details>
          <summary>Contradictory context</summary>
          <p>
            {item.contradictory}
          </p>
        </details>}{item.observations != null && <details>
          <summary>Underlying observations</summary>
          <pre className="overflow-x-auto text-xs">
            {JSON.stringify(
              item.observations,
              null,
              2
            )}
          </pre>
        </details>}</div>)}
    </section>
    <section className={panel}>
      <h2 className="text-lg font-semibold">Changes since previous assessment</h2>
      {!data.previous_assessment_id ? <p>First saved assessment. History starts here; historical revisions are not a real-time backtest.</p> : data.changes.length ? <ul className="space-y-2 text-sm">
        {data.changes.map((change, index) => <li key={index}>
          <strong>{change.dimension} {change.input}</strong>
          <pre className="overflow-x-auto whitespace-pre-wrap text-xs">{JSON.stringify(change.before)} → {JSON.stringify(change.after)}{change.revision_changed ? ' · input revision changed' : ''}</pre>
        </li>)}
      </ul> : <p>No dimension, input value, freshness or eligibility changes since the previous saved assessment.</p>}
    </section>
    <section className={panel}>
      <h2 className="text-lg font-semibold">Dataset audit and historical coverage</h2>
      <DataFreshness sources={[
        'eia_weekly',
        'pricing',
        'cftc_cot',
        'steo',
        'jodi',
        'opec'
      ]} />
      <p className="text-sm">
        {data.audit.note}
      </p>
      <p className="text-xs text-muted">Catalog published {data.audit.catalog_published_at}</p>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr>
              {[
                'Source',
                'Series',
                'Fresh / stale / missing',
                'Available history',
                'Verified / usable recent',
                'Null values / cadence gaps',
                'Non-OK sync statuses'
              ].map(label => <th
                className="p-2"
                key={label}
              >
                {label}
              </th>)}
            </tr>
          </thead>
          <tbody>
            {data.audit.sources.map(source => <tr
              className="border-t border-edge"
              key={source.source}
            >
              <td className="p-2">
                {source.source}
              </td>
              <td className="p-2">
                {source.series}
              </td>
              <td className="p-2">{source.freshness.fresh || 0} / {source.freshness.stale || 0} / {source.freshness.missing || 0}</td>
              <td className="p-2">{source.first} — {source.latest}</td>
              <td className="p-2">{source.verified_series ?? '—'} / {source.usable_recent ?? '—'}</td>
              <td className="p-2">{source.null_or_invalid_observations ?? '—'} / {source.missing_history_slots ?? '—'}</td>
              <td className="p-2">
                {source.failed_sync}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
      <details>
        <summary>Dataset-level completeness and detailed customs audit</summary>
        <pre className="overflow-x-auto text-xs">
          {JSON.stringify(
            {
              datasets: data.audit.datasets,
              trade: data.audit.trade_datasets,
              forecastAndPriceArchives: data.audit.auxiliary_datasets
            },
            null,
            2
          )}
        </pre>
      </details>
    </section>
    <section className={panel}>
      <h2 className="text-lg font-semibold">Explicit methodology</h2>
      <p className="text-sm">Assessments are calculated during sync and retain their preparation date. Weekly change compares the mean of the
        latest four reports with the preceding four. Monthly change compares adjacent completed months. Daily context
        compares seven days; price context uses five weekdays. Missing slots, including a newer reported period with a
        null value, invalidate comparisons. A zero prior mean cannot produce an eligible production or flow percentage
        change. Flow votes require a change of at least ±1% and a confirming seasonal percentile (≥60 for growth; ≤40
        for contraction). Production growth ≥1% is bearish; contraction ≤−1% is bullish. Inventories at or below the
        20th seasonal percentile are bullish; at or above the 80th are bearish. Positioning compares managed-money net
        contracts divided by same-date open interest: ±1 percentage point determines direction.</p>
      <p className="text-sm">Seasonal percentiles compare the current observation with prior same-month observations within 1826 days; at least 15
        weekly, four monthly or 60 daily observations are required. Inventory, flow, aviation and degree-day context
        uses same-month comparisons. Other percentiles use trailing 1826 days with minimum samples of 52 weekly, 24
        monthly or 252 daily observations. Ties receive half weight.</p>
      <p className="text-sm">At least 75% of each family's selected inputs must be eligible. Each family has one vote; conflicting directional
        observations within a family make its vote neutral. A dimension needs two agreeing families with no opposing
        family to be directional. Otherwise it is neutral, with insufficient evidence explicitly labelled. Overall
        requires two agreeing fundamental dimensions without opposition. Stale or incomplete inputs cannot vote. Fetch
        failures and conflicting evidence lower confidence; global confidence is capped at medium. Freshness
        thresholds and exact input hashes are shown per observation.</p>
      <p className="text-sm">Market confirmation combines the Curve and Products dimensions with the same family rule; it never changes fundamental
        votes. Curve classifies CL1−CL2, CL1−CL3 and CL1−CL6 from listed contracts against a flat band of 0.10% of the
        front price per month: two agreeing spreads with none opposing give backwardation or contango, opposing
        spreads are mixed. Steepening/flattening uses the 5-session CL1−CL6 change (±0.25 USD/bbl); changes across a
        roll are excluded. Products gives gasoline and distillate one family vote each from their crack (listed or
        spot, never both; percentile ≥80 bullish / ≤20 bearish), seasonal stocks and product supplied. Volatility
        regimes use the CL IV percentile: ≤20 suppressed, ≥80 elevated, ≥95 extreme, otherwise normal; skew is
        separate evidence. Options report the signed-GEX proxy regime, walls and flip proxy without positioning
        claims. Macro uses the Board’s broad dollar index and 10-year real yield for financial conditions. The
        risk-on/off group needs two agreeing signals from VIX, the high-yield spread and the S&amp;P 500. Current
        coverage is insufficient. Each assessment saves its thresholds.</p>
      {data.input_policy_key && <a
        className="text-accent-text underline"
        href={withBase(`/api/oil-market/input?assessment=${data.assessment_id}&series=${data.input_policy_key}`)}
        target="_blank"
        rel="noreferrer"
      >Complete source inclusion and exclusion policy</a>}
      {data.rules != null && <details>
        <summary>Saved rule parameters</summary>
        <pre className="overflow-x-auto text-xs">
          {JSON.stringify(
            data.rules,
            null,
            2
          )}
        </pre>
      </details>}
      <ul className="list-disc pl-5 text-sm space-y-1">
        {data.limitations.map(item => <li key={item}>
          {item}
        </li>)}
      </ul>
      {data.errors.length > 0 && <p className="text-amber-300">{data.errors.length} selected inputs could not be verified; see saved assessment for details.</p>}
    </section>
  </div>
}
export function OilEvidencePage() {
  const { id = '' } = useParams()
  const [searchParams] = useSearchParams()
  const saved = searchParams.get('assessment')
  const history = useApi(
    signal => saved ? load<EnergyHistory>(`/api/oil-market/input?assessment=${encodeURIComponent(saved)}&series=${encodeURIComponent(id)}`) : energyApi.history(id, signal),
    [
      id,
      saved
    ]
  )
  if (history.loading) return <LoadingState />
  if (history.error || !history.data) return <ErrorState message={history.error || 'Observation not found'} />
  return <div className="space-y-4 p-4 lg:p-7">
    <Link
      className="text-accent-text underline"
      to={saved ? `/oil-market?assessment=${encodeURIComponent(saved)}` : '/oil-market'}
    >Back to Oil Market Overview</Link>
    <EnergyHistoryChart
      key={id}
      history={history.data}
    />
    <a
      href={saved ? `/api/oil-market/input?assessment=${encodeURIComponent(saved)}&series=${encodeURIComponent(id)}` : `/api/energy/series/${id}`}
      className="text-accent-text underline"
      target="_blank"
      rel="noreferrer"
    >Underlying normalized observations and revisions</a>
    <p className="text-xs text-muted">
      {saved ? 'Frozen input used in the selected assessment. Positioning links show the underlying net contracts; the assessment normalizes these by same-date open interest.' : 'Latest normalized history.'}
    </p>
  </div>
}
