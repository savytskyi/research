import { useState } from 'react'
import { useApi } from '../hooks/useApi'
import { ErrorState, LoadingState } from './LoadingState'
import { fetchJson } from '../lib/http.ts'

// Market Intelligence -> Physical Markets.
// Qualitative physical-market indicator observations (initially Brent CFD curve).
// All entries are manual or extracted from the Hermes inbox; never numeric data, never scenario probabilities.

const API = '/api/market-intelligence'
const card = 'rounded-xl border border-edge bg-panel p-4'
const h2 = 'text-[11px] font-bold uppercase tracking-[0.18em] text-foreground'
const label = 'text-[10px] font-semibold uppercase tracking-widest text-muted'
const btn = 'rounded border border-edge px-2.5 py-1 text-xs text-foreground hover:bg-hover disabled:opacity-40'
const btnActive = 'rounded border border-accent/60 bg-accent/10 px-2.5 py-1 text-xs font-medium text-accent-text'
const inputCls = 'w-full rounded border border-edge bg-transparent px-2 py-1.5 text-xs text-foreground focus:border-accent/60 focus:outline-none'
const textareaCls = 'w-full rounded border border-edge bg-transparent px-2 py-1.5 text-xs text-foreground focus:border-accent/60 focus:outline-none resize-none'
const selectCls = 'w-full rounded border border-edge bg-panel px-2 py-1.5 text-xs text-foreground focus:border-accent/60 focus:outline-none'

type MarketStructure = 'contango' | 'backwardation' | 'flat' | 'flattening' | 'steepening' | 'mixed' | 'unknown'
type StructureChange = 'weakening' | 'strengthening' | 'unchanged' | 'mixed' | 'unknown'
type Classification = 'reported_fact' | 'analyst_opinion'
type Status = 'draft' | 'approved'

interface Observation {
  id: number
  indicator_id: string
  indicator_name: string
  benchmark: string | null
  region: string | null
  source_name: string
  source_author: string | null
  source_url: string | null
  publication_date: string
  report_period: string | null
  observation_date: string | null
  market_structure: MarketStructure | null
  structure_change: StructureChange | null
  evidence_excerpt: string
  classification: Classification
  has_numeric_values: number
  futures_structure: MarketStructure | null
  agrees_with_futures: number | null
  origin: string
  hermes_event_id: string | null
  status: Status
  created_at: string
  updated_at: string
}

interface Indicator {
  id: string
  name: string
  benchmark: string | null
  region: string | null
}

interface ObservationsResponse {
  observations: Observation[]
  latest: Observation[]
  indicators: Indicator[]
  count: number
}

const STRUCTURE_LABELS: Record<string, string> = {
  contango: 'Contango', backwardation: 'Backwardation', flat: 'Flat',
  flattening: 'Flattening', steepening: 'Steepening', mixed: 'Mixed', unknown: 'Unknown',
}
const CHANGE_LABELS: Record<string, string> = {
  weakening: 'Weakening', strengthening: 'Strengthening', unchanged: 'Unchanged',
  mixed: 'Mixed', unknown: 'Unknown',
}

const STRUCTURE_CLASS: Record<string, string> = {
  contango: 'border-sky-700/50 bg-sky-900/30 text-sky-400',
  backwardation: 'border-amber-700/50 bg-amber-900/30 text-amber',
  flat: 'border-edge text-muted',
  flattening: 'border-sky-700/40 text-sky-400',
  steepening: 'border-amber-700/40 text-amber',
  mixed: 'border-line/40 text-muted',
  unknown: 'border-edge text-muted',
}

const CHANGE_CLASS: Record<string, string> = {
  weakening: 'text-sky-400', strengthening: 'text-amber', unchanged: 'text-muted',
  mixed: 'text-muted', unknown: 'text-muted',
}

function StructureBadge({ value }: { value: string | null }) {
  if (!value) return null
  return (
    <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${STRUCTURE_CLASS[value] || 'border-edge text-muted'}`}>
      {STRUCTURE_LABELS[value] || value}
    </span>
  )
}

async function getJson<T>(url: string, init?: RequestInit): Promise<T> {
  return fetchJson<T>(url, { ...init, failure: status => `Request failed (${status})` })
}

function formatDate(iso: string | null) {
  if (!iso) return '—'
  // A date without a time is a calendar day. As a Date it would be midnight UTC, the day before in the Americas.
  if (iso.length <= 10) return iso
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso.slice(0, 10) : d.toLocaleDateString('en-CA')
}

// ------------------------------------------------------------------ LatestCard
function LatestCard({ obs }: { obs: Observation }) {
  const disagreement = obs.futures_structure && obs.market_structure &&
    obs.market_structure !== obs.futures_structure
  return (
    <div className={card}>
      <div className="flex items-start justify-between gap-3">
        <div>
          <span className={`${label} mb-1 block`}>Latest observation</span>
          <div className="text-sm font-semibold text-foreground">{obs.indicator_name}</div>
          {obs.benchmark && <div className="text-xs text-muted mt-0.5">{obs.benchmark}{obs.region ? ` · ${obs.region}` : ''}</div>}
        </div>
        <div className="flex flex-wrap gap-1 justify-end">
          {obs.market_structure && <StructureBadge value={obs.market_structure} />}
          {obs.structure_change && (
            <span className={`text-[10px] font-semibold uppercase ${CHANGE_CLASS[obs.structure_change] || ''}`}>
              {CHANGE_LABELS[obs.structure_change]}
            </span>
          )}
          {obs.status === 'draft' && (
            <span className="rounded border border-amber/40 bg-amber/10 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber">
              Pending review
            </span>
          )}
        </div>
      </div>

      {disagreement && (
        <div className="mt-3 rounded-lg border border-amber/30 bg-amber/5 px-3 py-2 text-xs text-amber">
          <span className="font-semibold">Disagrees with listed futures:</span> physical {STRUCTURE_LABELS[obs.market_structure!]} vs. futures {STRUCTURE_LABELS[obs.futures_structure!]}
        </div>
      )}

      <blockquote className="mt-3 border-l-2 border-accent/40 pl-3 text-xs text-subtle italic leading-relaxed">
        {obs.evidence_excerpt}
      </blockquote>

      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">
        <span>
          <span className="font-semibold text-muted">{obs.source_name}</span>
          {obs.source_author && ` · ${obs.source_author}`}
        </span>
        <span>{formatDate(obs.publication_date)}{obs.report_period ? ` (${obs.report_period})` : ''}</span>
        <span className={obs.classification === 'reported_fact' ? 'text-emerald-500' : 'text-muted'}>
          {obs.classification === 'reported_fact' ? 'Reported fact' : 'Analyst opinion'}
        </span>
        {obs.source_url && (
          <a href={obs.source_url} target="_blank" rel="noopener noreferrer" className="text-accent-text hover:underline">
            Source
          </a>
        )}
      </div>
    </div>
  )
}

// ------------------------------------------------------------------ ObservationRow
function ObservationRow({ obs, onApprove }: { obs: Observation; onApprove?: (id: number) => void }) {
  const [expanded, setExpanded] = useState(false)
  const disagreement = obs.futures_structure && obs.market_structure && obs.market_structure !== obs.futures_structure

  return (
    <div className="border-b border-edge last:border-0">
      <button
        className="w-full flex items-start gap-3 px-4 py-3 text-left hover:bg-hover transition-colors"
        onClick={() => setExpanded(e => !e)}
      >
        <div className="flex-1 min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-medium text-foreground truncate">{obs.indicator_name}</span>
            {obs.market_structure && <StructureBadge value={obs.market_structure} />}
            {obs.structure_change && (
              <span className={`text-[10px] font-semibold ${CHANGE_CLASS[obs.structure_change] || ''}`}>
                {CHANGE_LABELS[obs.structure_change]}
              </span>
            )}
            {disagreement && (
              <span className="text-[10px] text-amber font-semibold">≠ futures</span>
            )}
            {obs.status === 'draft' && (
              <span className="rounded border border-amber/40 px-1 py-px text-[10px] text-amber">draft</span>
            )}
          </div>
          <div className="mt-0.5 text-[11px] text-muted">
            {obs.source_name}{obs.source_author ? ` · ${obs.source_author}` : ''} &middot; {formatDate(obs.publication_date)}{obs.report_period ? ` (${obs.report_period})` : ''}
          </div>
        </div>
        <span className="text-muted text-[10px] mt-0.5 shrink-0">{expanded ? '▲' : '▼'}</span>
      </button>

      {expanded && (
        <div className="px-4 pb-4 space-y-2">
          <blockquote className="border-l-2 border-accent/40 pl-3 text-xs text-subtle italic leading-relaxed">
            {obs.evidence_excerpt}
          </blockquote>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">
            {obs.futures_structure && (
              <span>Futures structure: <span className="text-subtle">{STRUCTURE_LABELS[obs.futures_structure]}</span></span>
            )}
            {obs.agrees_with_futures !== null && obs.agrees_with_futures !== undefined && (
              <span>Agrees with futures: <span className={obs.agrees_with_futures ? 'text-emerald-400' : 'text-amber'}>
                {obs.agrees_with_futures ? 'Yes' : 'No'}
              </span></span>
            )}
            <span className={obs.classification === 'reported_fact' ? 'text-emerald-500' : 'text-muted'}>
              {obs.classification === 'reported_fact' ? 'Reported fact' : 'Analyst opinion'}
            </span>
            {obs.has_numeric_values ? <span className="text-muted">Numeric data: unavailable</span> : null}
            {obs.origin === 'hermes' && <span className="text-muted">From Hermes inbox</span>}
            {obs.source_url && (
              <a href={obs.source_url} target="_blank" rel="noopener noreferrer" className="text-accent-text hover:underline">
                Source ↗
              </a>
            )}
          </div>
          {obs.status === 'draft' && onApprove && (
            <button className={`${btn} text-emerald-400 border-emerald-700/50 hover:bg-emerald-900/20`} onClick={() => onApprove(obs.id)}>
              Approve
            </button>
          )}
        </div>
      )}
    </div>
  )
}

// ------------------------------------------------------------------ EntryForm
interface FormState {
  indicator_id: string
  indicator_name: string
  source_name: string
  source_author: string
  source_url: string
  publication_date: string
  report_period: string
  observation_date: string
  market_structure: string
  structure_change: string
  evidence_excerpt: string
  classification: Classification
  futures_structure: string
  agrees_with_futures: string
}

const EMPTY_FORM: FormState = {
  indicator_id: 'brent_cfd_curve',
  indicator_name: '',
  source_name: '',
  source_author: '',
  source_url: '',
  publication_date: '',
  report_period: '',
  observation_date: '',
  market_structure: '',
  structure_change: '',
  evidence_excerpt: '',
  classification: 'reported_fact',
  futures_structure: '',
  agrees_with_futures: '',
}

function EntryForm({ onSaved }: { onSaved: () => void }) {
  const [form, setForm] = useState<FormState>(EMPTY_FORM)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const set = (key: keyof FormState) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) =>
    setForm(f => ({ ...f, [key]: e.target.value }))

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setSaving(true)
    setError(null)
    try {
      const body: Record<string, unknown> = {
        indicator_id: form.indicator_id,
        source_name: form.source_name.trim(),
        publication_date: form.publication_date.trim(),
        evidence_excerpt: form.evidence_excerpt.trim(),
        classification: form.classification,
      }
      if (form.indicator_name.trim()) body.indicator_name = form.indicator_name.trim()
      if (form.source_author.trim()) body.source_author = form.source_author.trim()
      if (form.source_url.trim()) body.source_url = form.source_url.trim()
      if (form.report_period.trim()) body.report_period = form.report_period.trim()
      if (form.observation_date.trim()) body.observation_date = form.observation_date.trim()
      if (form.market_structure) body.market_structure = form.market_structure
      if (form.structure_change) body.structure_change = form.structure_change
      if (form.futures_structure) body.futures_structure = form.futures_structure
      if (form.agrees_with_futures === 'yes') body.agrees_with_futures = true
      else if (form.agrees_with_futures === 'no') body.agrees_with_futures = false

      await getJson(`${API}/observation_save`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(body),
      })
      setForm(EMPTY_FORM)
      onSaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Save failed')
    } finally {
      setSaving(false)
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div>
          <label className={`${label} mb-1 block`}>Indicator</label>
          <select className={selectCls} value={form.indicator_id} onChange={set('indicator_id')}>
            <option value="brent_cfd_curve">Physical Brent CFD curve</option>
            <option value="other">Other (specify name below)</option>
          </select>
        </div>
        {form.indicator_id === 'other' && (
          <div>
            <label className={`${label} mb-1 block`}>Indicator name</label>
            <input className={inputCls} value={form.indicator_name} onChange={set('indicator_name')} placeholder="e.g. Dubai crude premium" />
          </div>
        )}
        <div>
          <label className={`${label} mb-1 block`}>Source</label>
          <input className={inputCls} required value={form.source_name} onChange={set('source_name')} placeholder="e.g. Weekly market newsletter" />
        </div>
        <div>
          <label className={`${label} mb-1 block`}>Author</label>
          <input className={inputCls} value={form.source_author} onChange={set('source_author')} placeholder="e.g. Analyst name" />
        </div>
        <div>
          <label className={`${label} mb-1 block`}>Publication date</label>
          <input className={inputCls} required type="date" value={form.publication_date} onChange={set('publication_date')} />
        </div>
        <div>
          <label className={`${label} mb-1 block`}>Report period</label>
          <input className={inputCls} value={form.report_period} onChange={set('report_period')} placeholder="e.g. W46" />
        </div>
        <div>
          <label className={`${label} mb-1 block`}>Market structure</label>
          <select className={selectCls} value={form.market_structure} onChange={set('market_structure')}>
            <option value="">— not specified —</option>
            {Object.entries(STRUCTURE_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </div>
        <div>
          <label className={`${label} mb-1 block`}>Direction of change</label>
          <select className={selectCls} value={form.structure_change} onChange={set('structure_change')}>
            <option value="">— not specified —</option>
            {Object.entries(CHANGE_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </div>
        <div>
          <label className={`${label} mb-1 block`}>Concurrent futures structure</label>
          <select className={selectCls} value={form.futures_structure} onChange={set('futures_structure')}>
            <option value="">— not specified —</option>
            {Object.entries(STRUCTURE_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </div>
        <div>
          <label className={`${label} mb-1 block`}>Agrees with futures?</label>
          <select className={selectCls} value={form.agrees_with_futures} onChange={set('agrees_with_futures')}>
            <option value="">— unknown —</option>
            <option value="yes">Yes</option>
            <option value="no">No</option>
          </select>
        </div>
        <div>
          <label className={`${label} mb-1 block`}>Classification</label>
          <select className={selectCls} value={form.classification} onChange={set('classification')}>
            <option value="reported_fact">Reported fact</option>
            <option value="analyst_opinion">Analyst opinion / interpretation</option>
          </select>
        </div>
        <div>
          <label className={`${label} mb-1 block`}>Source URL</label>
          <input className={inputCls} type="url" value={form.source_url} onChange={set('source_url')} placeholder="https://…" />
        </div>
      </div>

      <div>
        <label className={`${label} mb-1 block`}>Evidence excerpt <span className="text-muted normal-case font-normal">(exact quote or close paraphrase)</span></label>
        <textarea
          className={textareaCls}
          required
          rows={3}
          value={form.evidence_excerpt}
          onChange={set('evidence_excerpt')}
          placeholder="The Brent CFD curve weakened into broader contango while major crude futures curves remained backwardated."
        />
        <p className="mt-1 text-[10px] text-muted">Never invent numeric values, CFD tenors or a full curve from qualitative commentary.</p>
      </div>

      {error && <p className="text-xs text-red-400">{error}</p>}

      <div className="flex gap-2">
        <button type="submit" disabled={saving} className={`${btn} text-emerald-400 border-emerald-700/50 hover:bg-emerald-900/20 disabled:opacity-40`}>
          {saving ? 'Saving…' : 'Save observation'}
        </button>
        <button type="button" className={btn} onClick={() => setForm(EMPTY_FORM)}>Clear</button>
      </div>
    </form>
  )
}

// ------------------------------------------------------------------ main panel
export function PhysicalObservationsPanel() {
  const [version, setVersion] = useState(0)
  const [showForm, setShowForm] = useState(false)
  const [filterStatus, setFilterStatus] = useState<'approved' | 'draft' | ''>('')
  const refresh = () => setVersion(v => v + 1)

  const result = useApi(
    signal => getJson<ObservationsResponse>(`${API}/observations${filterStatus ? `?status=${filterStatus}` : ''}`, { signal }),
    [version, filterStatus],
  )

  async function handleApprove(id: number) {
    try {
      await getJson(`${API}/observation_approve`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ id }),
      })
      refresh()
    } catch (err) {
      alert(err instanceof Error ? err.message : 'Approve failed')
    }
  }

  if (result.loading) return <LoadingState />
  if (result.error) return <ErrorState message={result.error} />
  const data = result.data!

  const latestApproved = data.latest.filter(o => o.status === 'approved')
  const draftCount = data.observations.filter(o => o.status === 'draft').length

  return (
    <div className="space-y-5">
      {/* Latest observations per indicator */}
      {latestApproved.length > 0 && (
        <div className="space-y-3">
          {latestApproved.map(obs => <LatestCard key={obs.id} obs={obs} />)}
        </div>
      )}

      {latestApproved.length === 0 && !showForm && (
        <div className={`${card} text-center py-8`}>
          <p className="text-sm text-muted">No approved observations yet.</p>
          <button className={`${btn} mt-3`} onClick={() => setShowForm(true)}>Add first observation</button>
        </div>
      )}

      {/* History */}
      {data.count > 0 && (
        <div className={card}>
          <div className="flex items-center justify-between mb-3">
            <span className={h2}>Observation history</span>
            <div className="flex gap-1">
              <button className={filterStatus === '' ? btnActive : btn} onClick={() => setFilterStatus('')}>All</button>
              <button className={filterStatus === 'approved' ? btnActive : btn} onClick={() => setFilterStatus('approved')}>Approved</button>
              {draftCount > 0 && (
                <button className={filterStatus === 'draft' ? btnActive : btn} onClick={() => setFilterStatus('draft')}>
                  Draft{draftCount > 0 ? ` (${draftCount})` : ''}
                </button>
              )}
            </div>
          </div>
          <div className="divide-y divide-edge -mx-4">
            {data.observations.map(obs => (
              <ObservationRow key={obs.id} obs={obs} onApprove={handleApprove} />
            ))}
          </div>
        </div>
      )}

      {/* Add / edit form */}
      <div className={card}>
        <div className="flex items-center justify-between mb-4">
          <span className={h2}>Add observation</span>
          <button className={showForm ? btnActive : btn} onClick={() => setShowForm(f => !f)}>
            {showForm ? 'Cancel' : '+ New'}
          </button>
        </div>
        {showForm && (
          <EntryForm onSaved={() => {
            setShowForm(false)
            refresh()
          }} />
        )}
        {!showForm && (
          <p className="text-xs text-muted">
            Record a qualitative physical-market indicator observation. All entries require an exact evidence excerpt.
            Numeric values and tenor details must not be invented or approximated from qualitative commentary.
          </p>
        )}
      </div>
    </div>
  )
}
