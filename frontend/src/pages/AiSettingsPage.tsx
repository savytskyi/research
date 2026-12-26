import { useEffect, useState, type ReactNode } from 'react'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { recoveryCall } from '../components/recovery/api'
import { button, field, panel } from '../components/ResearchControls'
import { withBase } from '../lib/basePath'
import { aiAdmin, type AiSettings, type AuditEntry, type ProviderStatus, type SettingsDocument, type Token } from '../sections/ai-research/api'

const message = (reason: unknown) => reason instanceof Error ? reason.message : String(reason)
const noChoice = { enabled: false, base_url: null, models: [], local: false }

type Run = (work: () => Promise<void>) => Promise<void>

function Section({ title, about, children }: { title: string; about?: ReactNode; children: ReactNode }) {
  return <section className={`${panel} space-y-3`} aria-label={title}>
    <h2 className="text-section font-semibold">{title}</h2>
    {about && <p className="max-w-3xl text-sm text-muted">{about}</p>}
    {children}
  </section>
}

function Check({ label, checked, onChange }: { label: string; checked: boolean; onChange: (value: boolean) => void }) {
  return <label className="flex items-center gap-2 text-body"><input type="checkbox" checked={checked} onChange={event => onChange(event.target.checked)} />{label}</label>
}

function NumberField({ label, value, min, max, onChange }: { label: string; value: number; min: number; max: number; onChange: (value: number) => void }) {
  return <label className="grid gap-1 text-table text-muted">{label}
    <input type="number" className={field} value={value} min={min} max={max} onChange={event => onChange(Number(event.target.value))} /></label>
}

function Provider({ status, settings, change, run, reload }: {
  status: ProviderStatus; settings: AiSettings; change: (next: AiSettings) => void; run: Run; reload: () => Promise<void>
}) {
  const [key, setKey] = useState('')
  const [model, setModel] = useState('')
  const [result, setResult] = useState('')
  const choice = settings.providers[status.id] ?? noChoice
  const update = (values: Partial<typeof choice>) => change({ ...settings, providers: { ...settings.providers, [status.id]: { ...choice, ...values } } })
  const saveKey = (action: 'save' | 'clear') => run(async () => {
    await recoveryCall(action, { name: status.key_setting, value: key })
    setKey('')
    await reload()
  })
  const test = () => run(async () => {
    setResult('Testing…')
    try {
      const found = await aiAdmin.test(status.id, model.trim() || undefined)
      const tools = found.tool_calling ? 'The model answered and can use tools.' : 'The model answered but did not call the test tool, so it cannot read data reliably.'
      setResult(`Connected. ${found.models} models found. ${found.answered ? tools : 'Enter a model to test tool use.'}`)
    } catch (reason) {
      setResult(message(reason))
    }
  })
  return <li className="space-y-2 py-3">
    <div className="flex flex-wrap items-center gap-3">
      <Check label={status.name} checked={choice.enabled} onChange={enabled => update({ enabled })} />
      <span className="text-table text-muted">{status.configured ? 'Ready' : !choice.enabled ? 'Off' : status.key_required && !status.has_key ? 'No API key' : 'Not ready'}</span>
    </div>
    {choice.enabled && <div className="grid gap-2 md:grid-cols-2">
      {status.key_setting && <form className="flex gap-2" onSubmit={event => {
        event.preventDefault()
        void saveKey('save')
      }}>
        <input aria-label={`${status.name} API key`} type="password" autoComplete="off" className={`${field} min-w-0 flex-1`} value={key} onChange={event => setKey(event.target.value)}
          placeholder={status.has_key ? '•••••••• (set)' : status.key_required ? 'API key' : 'API key (optional)'} />
        <button className={button} disabled={!key}>Save key</button>
        {status.has_key && <button type="button" className={button} onClick={() => void saveKey('clear')}>Clear</button>}
      </form>}
      {!status.key_required && <input aria-label={`${status.name} address`} className={field} value={choice.base_url ?? ''} placeholder={status.default_base_url ?? 'http://127.0.0.1:8080/v1'}
        onChange={event => update({ base_url: event.target.value.trim() || null })} />}
      <input aria-label={`${status.name} additional models`} className={field} defaultValue={choice.models.join(', ')} placeholder="Additional model IDs, separated by commas"
        onChange={event => update({ models: event.target.value.split(',').map(item => item.trim()).filter(Boolean) })} />
      {status.can_be_local && <Check label="The model runs on this computer or my private network" checked={choice.local} onChange={local => update({ local })} />}
      <div className="flex gap-2">
        <input aria-label={`${status.name} test model`} className={`${field} min-w-0 flex-1`} value={model} placeholder="Model ID to test (sends one small request)" onChange={event => setModel(event.target.value)} />
        <button type="button" className={button} onClick={() => void test()}>Test</button>
      </div>
      {result && <p role="status" className="text-table text-muted md:col-span-2">{result}</p>}
    </div>}
  </li>
}

function Disclosure({ page, settings, change }: { page: SettingsDocument; settings: AiSettings; change: (next: AiSettings) => void }) {
  const allowed = new Set(settings.allowed_providers)
  const restricted = page.disclosure.filter(row => row.classification !== 'VERIFIED_PERMITTED')
  const open = page.disclosure.filter(row => row.classification === 'VERIFIED_PERMITTED')
  const toggle = (id: string, on: boolean) => {
    if (on) allowed.add(id)
    else allowed.delete(id)
    change({ ...settings, allowed_providers: [...allowed].sort() })
  }
  return <Section title="Data disclosure" about={<>External models and MCP clients receive values only from providers whose terms were verified to allow it: {open.map(row => row.name).join(', ')}.
    Everything else is withheld until you allow it here. Allow a provider only if your agreement with it permits sending its data to a third party. Local models and this screen are not affected.</>}>
    <details><summary className="cursor-pointer text-body text-accent-text">Providers with conditions ({restricted.length}, {settings.allowed_providers.length} allowed)</summary>
      <ul className="mt-2 divide-y divide-edge">{restricted.map(row => <li key={row.id} className="grid gap-1 py-2 md:grid-cols-[16rem_minmax(0,1fr)]">
        <Check label={row.name} checked={allowed.has(row.id)} onChange={on => toggle(row.id, on)} />
        <p className="text-table text-muted">{row.classification.toLowerCase().replaceAll('_', ' ')}{row.note && ` · ${row.note}`}
          {row.terms?.startsWith('http') && <> · <a className="text-accent-text hover:underline" href={row.terms} target="_blank" rel="noreferrer">Terms</a></>}</p>
      </li>)}</ul>
    </details>
  </Section>
}

function clients(url: string) {
  return [
    ['Claude Code', `claude mcp add --transport http savytskyi-research ${url} --header "Authorization: Bearer YOUR_TOKEN"`],
    ['Codex (~/.codex/config.toml)', `[mcp_servers.savytskyi-research]\nurl = "${url}"\nbearer_token_env_var = "SAVYTSKYI_MCP_TOKEN"`],
    ['Cursor (~/.cursor/mcp.json)', JSON.stringify({ mcpServers: { 'savytskyi-research': { url, headers: { Authorization: 'Bearer YOUR_TOKEN' } } } }, null, 2)],
  ]
}

function Mcp({ settings, change, run }: { settings: AiSettings; change: (next: AiSettings) => void; run: Run }) {
  const [tokens, setTokens] = useState<Token[]>()
  const [audit, setAudit] = useState<AuditEntry[]>()
  const [created, setCreated] = useState<Token>()
  const [draft, setDraft] = useState({ name: '', scope: 'sql', channel: 'external', expires_days: '' })
  const url = `${window.location.origin}${withBase('/mcp')}`
  const load = async () => {
    setTokens((await aiAdmin.tokens()).tokens)
    setAudit((await aiAdmin.audit()).entries)
  }
  const create = () => run(async () => {
    setCreated(await aiAdmin.createToken({ ...draft, expires_days: Number(draft.expires_days) || null }))
    setDraft({ ...draft, name: '' })
    await load()
  })
  return <Section title="MCP server" about="Other AI applications can use the same read-only tools without a provider key here. Every client needs its own access token. The server is reachable only where this dashboard is.">
    <Check label="Enable the MCP server" checked={settings.mcp_enabled} onChange={mcp_enabled => change({ ...settings, mcp_enabled })} />
    <p className="text-body">Address: <code className="break-all">{url}</code></p>
    <details><summary className="cursor-pointer text-body text-accent-text">Connection examples</summary>
      <dl className="mt-2 space-y-2">{clients(url).map(([name, text]) => <div key={name}><dt className="text-table text-muted">{name}</dt>
        <dd><pre className="overflow-x-auto rounded-panel border border-edge bg-ink p-2 text-table">{text}</pre></dd></div>)}</dl>
      <p className="mt-2 max-w-3xl text-table text-muted">Claude Desktop and ChatGPT open remote connections from their own cloud, so they cannot reach a private address.
        Claude Desktop can start the server locally instead. docs/ai-research.md has the configuration.</p>
    </details>
    <form className="flex flex-wrap items-end gap-2" onSubmit={event => {
      event.preventDefault()
      void create()
    }}>
      <input aria-label="Token name" className={field} placeholder="Name, for example Laptop" maxLength={80} value={draft.name} onChange={event => setDraft({ ...draft, name: event.target.value })} />
      <select aria-label="Access" className={field} value={draft.scope} onChange={event => setDraft({ ...draft, scope: event.target.value })}>
        <option value="sql">Data and read-only SQL</option><option value="data">Data</option><option value="metadata">Coverage and status only</option></select>
      <select aria-label="Client model" className={field} value={draft.channel} onChange={event => setDraft({ ...draft, channel: event.target.value })}>
        <option value="external">External AI (restricted data withheld)</option><option value="local">Local model (all data)</option></select>
      <input aria-label="Expires after days" type="number" min={1} max={3650} className={`${field} w-32`} placeholder="Expires (days)" value={draft.expires_days} onChange={event => setDraft({ ...draft, expires_days: event.target.value })} />
      <button className={button} disabled={!draft.name.trim()}>Create token</button>
      <button type="button" className={button} onClick={() => void run(load)}>{tokens ? 'Refresh' : 'Show tokens and activity'}</button>
    </form>
    {created?.token && <div role="status" className="rounded-panel border border-accent p-3 text-body"><p>Copy the token for {created.name} now. It is not shown again.</p>
      <code className="break-all">{created.token}</code></div>}
    {tokens && <ul className="divide-y divide-edge text-body">{tokens.map(token => <li key={token.id} className="flex flex-wrap items-center gap-3 py-2">
      <span className="font-medium">{token.name}</span>
      <span className="flex-1 text-table text-muted">{token.scope} · {token.channel} · created {token.created_at.slice(0, 10)}{token.expires_at && ` · expires ${token.expires_at.slice(0, 10)}`}
        {token.last_used_at ? ` · last used ${token.last_used_at.slice(0, 16).replace('T', ' ')}` : ' · never used'}</span>
      {token.revoked_at ? <span className="text-table text-muted">Revoked</span>
        : <button type="button" className={button} onClick={() => void run(async () => {
          await aiAdmin.revoke(token.id)
          await load()
        })}>Revoke</button>}
    </li>)}{!tokens.length && <li className="py-2 text-table text-muted">No tokens.</li>}</ul>}
    {audit && <details><summary className="cursor-pointer text-body text-accent-text">Recent tool calls ({audit.length})</summary>
      <div className="mt-2 max-h-96 overflow-auto"><table className="w-full text-table"><thead><tr className="text-left text-muted">{['Time (UTC)', 'Client', 'Tool', 'Arguments', 'Result', 'Withheld'].map(name => <th key={name} className="px-2 py-1 font-medium">{name}</th>)}</tr></thead>
        <tbody>{audit.map(row => <tr key={row.id} className="border-t border-edge align-top"><td className="whitespace-nowrap px-2 py-1">{row.at.slice(0, 19).replace('T', ' ')}</td><td className="px-2 py-1">{row.client}</td>
          <td className="px-2 py-1">{row.tool}</td><td className="max-w-sm break-words px-2 py-1 text-muted">{row.arguments}</td><td className="px-2 py-1">{row.ok ? `${row.elapsed_ms} ms` : row.error}</td><td className="px-2 py-1">{row.withheld}</td></tr>)}</tbody></table></div>
    </details>}
  </Section>
}

export default function AiSettingsPage() {
  const [page, setPage] = useState<SettingsDocument>()
  const [draft, setDraft] = useState<AiSettings>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let active = true
    aiAdmin.settings().then(found => {
      if (!active) return
      setPage(found)
      setDraft(found.settings)
    }, reason => active && setError(message(reason)))
    return () => {
      active = false
    }
  }, [])
  const run: Run = async work => {
    setBusy(true)
    setError('')
    try {
      await work()
    } catch (reason) {
      setError(message(reason))
    } finally {
      setBusy(false)
    }
  }
  if (!page || !draft) return error ? <ErrorState message={error} hint={null} /> : <LoadingState label="Starting AI Research…" />
  const changed = JSON.stringify(draft) !== JSON.stringify(page.settings)
  const save = () => run(async () => {
    const saved = await aiAdmin.save(draft)
    setPage(saved)
    setDraft(saved.settings)
  })
  const reload = async () => setPage(await aiAdmin.settings())
  return <div className="space-y-4">
    <PageHeader eyebrow="Administration / Settings" title="AI Research" subtitle="Chat with your own model provider, and give other AI applications read-only access over MCP." />
    {error && <ErrorState message={error} hint={null} />}
    <Section title="Chat" about="Chat works with any provider below. API keys are encrypted, stay on this computer and are never shown again.">
      <Check label="Enable AI Chat" checked={draft.chat_enabled} onChange={chat_enabled => setDraft({ ...draft, chat_enabled })} />
      <ul className="divide-y divide-edge">{page.status.providers.map(status => <Provider key={status.id} status={status} settings={draft} change={setDraft} run={run} reload={reload} />)}</ul>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <label className="grid gap-1 text-table text-muted">Default provider
          <select className={field} value={draft.default_provider ?? ''} onChange={event => setDraft({ ...draft, default_provider: event.target.value || null })}>
            <option value="">None</option>{page.status.providers.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label className="grid gap-1 text-table text-muted">Default model
          <input className={field} value={draft.default_model ?? ''} onChange={event => setDraft({ ...draft, default_model: event.target.value.trim() || null })} /></label>
        <NumberField label="Keep conversations (days, 0 = always)" value={draft.retention_days} min={0} max={3650} onChange={retention_days => setDraft({ ...draft, retention_days })} />
        <NumberField label="Tool calls per answer" value={draft.max_tool_calls} min={1} max={60} onChange={max_tool_calls => setDraft({ ...draft, max_tool_calls })} />
        <NumberField label="Output tokens per response" value={draft.max_output_tokens} min={500} max={64_000} onChange={max_output_tokens => setDraft({ ...draft, max_output_tokens })} />
        <NumberField label="Total tokens per answer" value={draft.max_turn_tokens} min={10_000} max={5_000_000} onChange={max_turn_tokens => setDraft({ ...draft, max_turn_tokens })} />
        <NumberField label="MCP calls per minute and client" value={draft.mcp_calls_per_minute} min={1} max={600} onChange={mcp_calls_per_minute => setDraft({ ...draft, mcp_calls_per_minute })} />
      </div>
    </Section>
    <Disclosure page={page} settings={draft} change={setDraft} />
    <Mcp settings={draft} change={setDraft} run={run} />
    <div className="flex items-center gap-3">
      <button type="button" className={button} disabled={!changed || busy} onClick={() => void save()}>Save settings</button>
      <span className="text-table text-muted">{changed ? 'There are unsaved changes.' : 'All changes are saved.'}</span>
    </div>
  </div>
}
