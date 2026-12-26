import { useEffect, useState } from 'react'
import { field } from '../../components/ResearchControls'
import { aiApi, type Model, type ProviderStatus } from './api.ts'

export type Choice = { provider: string; model: string }

/** Models come from the provider. Any other model ID can be typed. */
export function ModelPicker({ providers, choice, onChange, disabled }: {
  providers: ProviderStatus[]; choice: Choice; onChange: (choice: Choice) => void; disabled?: boolean
}) {
  const [found, setFound] = useState<{ provider: string; models: Model[]; error?: string }>()
  const { provider } = choice
  useEffect(() => {
    if (!provider) return
    const controller = new AbortController()
    aiApi.models(provider, controller.signal).then(
      ({ models }) => setFound({ provider, models }),
      reason => {
        if (!controller.signal.aborted) setFound({ provider, models: [], error: reason instanceof Error ? reason.message : String(reason) })
      })
    return () => controller.abort()
  }, [provider])
  const loaded = found?.provider === provider ? found : undefined
  const chosen = loaded?.models.find(model => model.id === choice.model)
  return <div className="flex min-w-0 flex-wrap items-center gap-2">
    <select aria-label="Provider" className={field} value={provider} disabled={disabled} onChange={event => onChange({ provider: event.target.value, model: '' })}>
      {!provider && <option value="">Provider</option>}
      {providers.map(item => <option key={item.id} value={item.id}>{item.name}{item.local ? ' (local)' : ''}</option>)}
    </select>
    <input aria-label="Model" className={`${field} w-56 min-w-0`} list="ai-models" value={choice.model} disabled={disabled} autoComplete="off"
      placeholder={provider && !loaded ? 'Loading models…' : 'Model ID'} onChange={event => onChange({ provider, model: event.target.value })} />
    <datalist id="ai-models">{loaded?.models.map(model => <option key={model.id} value={model.id}>{model.name}{model.tools === false ? ' (no tools)' : ''}</option>)}</datalist>
    {loaded?.error && <span className="text-label text-amber">{loaded.error}</span>}
    {chosen?.tools === false && <span className="text-label text-amber">This model cannot use tools, so it cannot read data.</span>}
  </div>
}
