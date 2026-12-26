import { useState } from 'react'
import { Link } from 'react-router-dom'
import { LoadingState } from '../components/LoadingState.tsx'
import { MultiInstrumentSelector } from '../components/MultiInstrumentSelector.tsx'
import { readEquityPreference, type EquityWatchlist } from '../lib/equityPreferences.ts'
import { optionTicker } from '../lib/optionTicker.ts'
import { PageHeader } from '../components/PageHeader.tsx'
import { button, link, panel } from '../components/ResearchControls.ts'
import { useApi } from '../hooks/useApi.ts'
import { classes, optionsResearch, words, type CollectionAttempt } from '../lib/optionsResearch.ts'

function attemptText(attempt: CollectionAttempt) {
  return typeof attempt === 'string' ? attempt :
    [attempt.status && words(attempt.status), attempt.reason ?? attempt.error ?? attempt.detail].filter(Boolean).join(' · ')
}

export default function VolatilityCollectionPage() {
  const [revision, setRevision] = useState(0)
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState('')
  const [saveError, setSaveError] = useState('')
  const [onlyUncurrent, setOnlyUncurrent] = useState(false)
  const [watchlists] = useState(() => readEquityPreference('watchlists', { lists: [] as EquityWatchlist[] }).lists
    .map(list => ({ name: list.name, symbols: list.instruments.map(id => optionTicker(id)?.symbol ?? id) })))
  const { data, loading, error } = useApi(async signal => ({ ...await optionsResearch.collection(signal), revision }), [revision])
  const disabled = saving || loading || revision !== data?.revision
  const rows = [...(data?.rows ?? [])].sort((a, b) => a.symbol.localeCompare(b.symbol))
  const current = rows.filter(row => row.collection?.through === row.expected).length
  const shown = onlyUncurrent ? rows.filter(row => row.collection?.through !== row.expected) : rows

  async function save(action: 'add' | 'remove' | 'restore', keys?: string[]) {
    setSaving(true)
    setSaveError('')
    setNotice('')
    try {
      await optionsResearch.updateCollection(action, keys)
      setNotice(action === 'restore' ? 'Default collection watchlist restored.'
        : `${keys?.length ?? 0} ${keys?.length === 1 ? 'instrument' : 'instruments'} ${action === 'add' ? 'added to' : 'removed from'} daily collection.`)
      setRevision(value => value + 1)
    } catch (reason) {
      setSaveError(reason instanceof Error ? reason.message : 'Collection settings could not be saved.')
      return false
    } finally {
      setSaving(false)
    }
    return true
  }

  return <div className="space-y-4">
    <PageHeader eyebrow="Administration" title="Volatility collection"
      subtitle="Manage the shared daily collection watchlist and inspect scheduler outcomes."
      actions={<Link className={`text-sm ${link}`} to="/options/volatility">Open volatility monitor</Link>} />
    {data && <div className={`${panel} space-y-3`}>
      <MultiInstrumentSelector catalog={[...rows, ...data.candidates]} selected={rows.map(row => row.key)}
        discover={(symbol, signal, conId) => optionsResearch.discoverInstrument('collection', symbol, signal, conId)}
        onAdd={async selected => {
          if (!await save('add', selected.map(row => row.key))) throw new Error('Try adding the instruments again.')
        }}
        onRemove={async keys => { await save('remove', keys) }}
        watchlists={watchlists} disabled={disabled}
      />
      <button type="button" className={button} disabled={disabled} onClick={() => void save('restore')}>Restore defaults</button>
      <p className="text-xs text-muted">Changes apply on the next scheduled check. Removing instruments preserves their history.</p>
    </div>}
    {notice && <p role="status" className="text-sm text-muted">{notice}</p>}
    {(error || saveError) && <p role="alert" className="text-sm text-negative">{saveError || error}</p>}
    {loading && <LoadingState compact label="Loading collection status…" />}
    {data && <>
      <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-muted">
        <p>{current}/{rows.length} current · {data.checked_at ? `Scheduler checked ${new Date(data.checked_at).toLocaleString()}` : 'Awaiting first scheduler report'}</p>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={onlyUncurrent} onChange={event => setOnlyUncurrent(event.target.checked)} />
          Show only instruments needing attention
        </label>
      </div>
      {shown.length ? <div className="overflow-x-auto rounded-xl border border-edge bg-panel" role="region" aria-label="Volatility collection status" tabIndex={0}>
        <table className="w-full text-left text-xs">
          <thead className="whitespace-nowrap border-b border-edge text-muted"><tr>
            {['Instrument', 'Asset class', 'Data through', 'Expected', 'Status / provider attempts'].map(name =>
              <th key={name} scope="col" className="px-3 py-2">{name}</th>)}
          </tr></thead>
          <tbody>{shown.map(row => {
            const state = row.collection
            const freshness = state?.through === row.expected ? 'Current'
              : state?.status === 'unavailable' ? 'Unavailable'
                : state?.through ? 'Stale' : state?.checked_at ? 'Missing' : 'Pending'
            const attempts = Object.entries(state?.attempts ?? {}).filter(([, attempt]) => attemptText(attempt))
            return <tr key={row.key} className="border-b border-edge last:border-0">
              <th scope="row" className="whitespace-nowrap px-3 py-2 font-normal">
                <Link to={`/options/volatility/${encodeURIComponent(row.key)}`} className={`font-mono ${link}`}>{row.symbol}</Link>
                <span className="block max-w-52 truncate text-muted" title={row.name}>{row.name}</span>
              </th>
              <td className="px-3 py-2 text-muted">{classes[row.kind] ?? row.kind}</td>
              <td className="whitespace-nowrap px-3 py-2 font-mono">{state?.through ?? '—'}</td>
              <td className="whitespace-nowrap px-3 py-2 font-mono">{row.expected}</td>
              <td className="min-w-52 px-3 py-2">
                <span className={freshness === 'Current' ? 'text-muted' : 'text-amber'}>{freshness}</span>
                {state?.capture_closed && freshness !== 'Current' && <span className="text-muted"> · Capture window closed</span>}
                {state?.source && <span className="text-muted"> · {words(state.source)}</span>}
                {(attempts.length > 0 || state?.missing?.length || state?.checked_at) && <details className="mt-1 text-muted">
                  <summary className="cursor-pointer">Last check details</summary>
                  {state?.checked_at && <p>{new Date(state.checked_at).toLocaleString()}</p>}
                  {state?.missing?.length ? <p>{state.missing.length} missing sessions in the latest attempt</p> : null}
                  {attempts.map(([source, attempt]) => <p key={source} className="break-words">{words(source)} · {attemptText(attempt)}</p>)}
                </details>}
              </td>
            </tr>
          })}</tbody>
        </table>
      </div> : <p className="text-sm text-muted">{onlyUncurrent ? 'All active instruments are current.' : 'No instruments are enabled for daily collection.'}</p>}
    </>}
  </div>
}
