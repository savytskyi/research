import { useEffect, useState } from 'react'
import { PageHeader } from '../components/PageHeader'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { withBase } from '../lib/basePath'
import { instant } from '../lib/dataSources'
import { fetchJson, postJson } from '../lib/http'
import { SaxoConnection } from './SaxoConnection'

type Provider = {
  id: string
  name: string
  datasets: string[]
  integration: string
  classification: string
  rights: Record<string, string>
  official: string | null
  terms: string | null
  contact: string | null
  licenseNote: string | null
  status: string | null
  configurable: boolean
  enabled: boolean
  basis: 'saved' | 'environment' | 'default' | 'settings_unavailable'
  override: boolean | null
  credentials: { name: string; configured: boolean; optional: boolean }[]
  sources: { id: string; name: string; status: string | null; lastSuccess: string | null; error: string | null }[]
}

const path = '/api/data-sources/settings'
const guide = '/api/data-sources/guide'
const uses = {
  automation: 'Automated access', personal: 'Personal research', trading: 'Personal trading',
  display: 'Local display', calculations: 'Local calculations', internal: 'Business research',
  retention: 'History', raw: 'Raw redistribution', derived: 'Derived redistribution',
  paid: 'Paid research', source: 'Independent adapter code',
}

const displayLabels: Record<string, string> = {
  NOT_APPLICABLE: 'N/A',
  VERIFIED_PERMITTED: 'Verified for the documented data',
  PERMISSION_OR_CONDITIONS: 'Permission or conditions apply',
  PROHIBITED_WITHOUT_GRANT: 'Restricted without a separate grant',
}

const useLabels: Record<string, string> = {
  restricted: 'Restricted under the cited terms',
  conditional: 'Allowed subject to conditions',
  unknown: 'Unresolved',
  independent: 'Code only',
  'N/A': 'N/A',
}

export default function ProviderSettingsPage() {
  const [providers, setProviders] = useState<Provider[] | null>(null)
  const [error, setError] = useState('')
  const [pending, setPending] = useState<string | null>(null)
  const [query, setQuery] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    void fetchJson<Provider[]>(path, { signal: controller.signal }).then(setProviders, error => {
      if (!controller.signal.aborted) setError(error.message)
    })
    return () => controller.abort()
  }, [])

  async function save(id: string, enabled: boolean | null) {
    setPending(id)
    setError('')
    try {
      setProviders(await postJson<Provider[]>(path, { id, enabled }))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not save provider setting')
    } finally {
      setPending(null)
    }
  }

  const settingsUnavailable = providers?.some(provider => provider.basis === 'settings_unavailable')
  const search = query.trim().toLowerCase()
  const visible = providers?.filter(provider =>
    [provider.id, provider.name, ...provider.datasets].join(' ').toLowerCase().includes(search))

  return (
    <div className="space-y-5">
      <PageHeader eyebrow="Administration / Settings" title="Data Sources"
        subtitle="Pause new collection without deleting history. Separate permissions may apply to stored data."
        actions={<a className="text-sm text-accent-text underline" href={withBase(guide)}>Licensing and setup guide</a>} />
      <p className="rounded-lg border border-edge bg-panel p-3 text-sm text-subtle">
        Third-party data is subject to provider terms. You are responsible for permission to collect, retain,
        display, and redistribute the data you use. For unresolved uses, check the applicable agreement or ask the provider. <a className="text-accent-text underline" href={withBase(guide)}>Data sources and usage rights</a>
      </p>
      {error && <ErrorState message={error} />}
      {settingsUnavailable && <ErrorState message="Provider collection is blocked until valid settings are restored. See the licensing and setup guide for recovery steps." />}
      {!providers && !error && <LoadingState compact label="Loading provider settings…" />}
      {providers && <>
        <input type="search" aria-label="Search providers and datasets" placeholder="Search providers and datasets"
          className="w-full max-w-sm rounded-md border border-edge bg-ink px-3 py-2 text-sm"
          value={query} onChange={event => setQuery(event.target.value)} />
        {visible?.length === 0 && <p className="text-sm text-muted">No providers match your search.</p>}
        <ul className="divide-y divide-edge rounded-xl border border-edge bg-panel">
          {visible?.map(provider => <li key={provider.id} className="grid gap-3 p-4 md:grid-cols-[minmax(0,1fr)_auto]">
            <div className="space-y-1">
              <h2 className="font-semibold">{provider.name}</h2>
              <p className="text-sm">{provider.datasets.join(' · ')}</p>
              <p className="text-xs text-muted">{provider.integration}</p>
              <p className="text-xs">
                Public display: {displayLabels[provider.classification] ?? 'Unresolved'} ·{' '}
                {provider.official && <><a className="text-accent-text underline" href={provider.official}>Official website</a> ·{' '} </>}
                {provider.terms && <><a className="text-accent-text underline" href={provider.terms}>Terms</a> ·{' '}</>}
                {provider.contact && <><a className="text-accent-text underline" href={provider.contact}>Contact</a> ·{' '}</>}
                <a className="text-accent-text underline" href={withBase(`${guide}?provider=${provider.id}`)}>Provider documentation</a>
              </p>
              {provider.rights && provider.status !== 'reference' && provider.status !== 'retired' &&
                <details className="text-xs text-muted">
                  <summary className="cursor-pointer">Use conditions</summary>
                  <dl className="grid grid-cols-2 gap-1 py-2">
                    {Object.entries(uses).map(([field, label]) =>
                      <div key={field}><dt>{label}</dt><dd className="font-medium text-body">
                        {useLabels[provider.rights[field]] ?? 'Unresolved'}
                      </dd></div>)}
                  </dl>
                </details>}
              {provider.licenseNote && <p className="text-xs text-muted">{provider.licenseNote}</p>}
              {!provider.configurable && !provider.credentials.length ? null : provider.id === 'saxo' ? <SaxoConnection enabled={provider.enabled} /> : <p className="text-xs text-muted">
                {provider.credentials.length ? provider.credentials.map(key =>
                  `${key.name} ${key.configured ? 'configured' : key.optional ? 'optional, unset' : 'unset'}`).join(' · ')
                  : 'No service credential configured for this integration'}
              </p>}
              {provider.sources.filter(source => source.status || source.lastSuccess || source.error).map(source =>
                <p key={source.id} className="text-xs text-muted">
                  {source.name} · {(source.status ?? 'unknown').replaceAll('_', ' ')} · Last success {instant(source.lastSuccess)}
                  {source.error && <span className="block text-negative">{source.error}</span>}
                </p>)}
            </div>
            {provider.configurable ? <div className="flex flex-col items-start gap-1">
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" role="switch" aria-label={`Enable ${provider.name} collection`}
                  checked={provider.enabled} disabled={pending !== null || settingsUnavailable}
                  onChange={event => void save(provider.id, event.target.checked)} />
                {provider.enabled ? 'Enabled' : 'Disabled'}
              </label>
              <span className="text-xs text-muted">{provider.basis === 'settings_unavailable' ? 'Settings unavailable' : provider.basis}</span>
              {provider.override !== null && <button type="button" className="text-xs text-accent-text underline"
                disabled={pending !== null} onClick={() => void save(provider.id, null)}>Use default</button>}
            </div> : <span className="text-xs capitalize text-muted">{provider.status ?? 'Reference'}</span>}
          </li>)}
        </ul>
      </>}
    </div>
  )
}
