import type { ChartConfig } from '@savytskyi/charts/core/config'
import { adminJson } from '../../lib/adminAccess.ts'
import { fetchApi, fetchJson, postJson, readJson } from '../../lib/http.ts'

export type ProviderStatus = {
  id: string; name: string; configured: boolean; enabled: boolean; key_setting: string | null; has_key: boolean; key_required: boolean
  base_url: string | null; default_base_url: string | null; models: string[]; can_be_local: boolean; local: boolean; private_address: boolean
}
export type Status = {
  chat_enabled: boolean; mcp_enabled: boolean; providers: ProviderStatus[]; default_provider: string | null; default_model: string | null
}
export type Model = { id: string; name: string; tools: boolean | null; context: number | null }
export type Conversation = { id: string; title: string; updated_at: string; provider: string | null; model: string | null }

type SeriesConfig = ChartConfig['series'][number]
export type ToolChart = {
  title: string; kind: 'timeseries' | 'seasonality' | 'histogram' | 'scatter'
  series: (Pick<SeriesConfig, 'dataset' | 'label' | 'axis'> & { id: string })[]
  datasets: Record<string, unknown>
}
export type ToolStep = {
  id: string; name: string; arguments: Record<string, unknown>; ok?: boolean; elapsed_ms?: number
  withheld?: string[]; local?: unknown; chart?: ToolChart | null
}
export type Usage = { input: number; output: number; cached: number; tool_calls: number; cost_usd: number | null; local: boolean }
export type Message = {
  id: number; role: 'user' | 'assistant' | 'tool'; created_at: string; text?: string; results?: ToolStep[]
  model?: string; provider?: string; stop?: string; stopped?: boolean; usage?: Usage
}
export type Transcript = Conversation & { messages: Message[]; answering: boolean }

const root = '/api/ai'
export const aiApi = {
  status: (signal?: AbortSignal) => fetchJson<Status>(`${root}/status`, { signal }),
  models: (provider: string, signal?: AbortSignal) => fetchJson<{ models: Model[] }>(`${root}/providers/${provider}/models`, { signal }),
  conversations: (signal?: AbortSignal) => fetchJson<{ conversations: Conversation[] }>(`${root}/conversations`, { signal }),
  conversation: (id: string, signal?: AbortSignal) => fetchJson<Transcript>(`${root}/conversations/${id}`, { signal }),
  create: () => postJson<Conversation>(`${root}/conversations`, {}),
  rename: (id: string, title: string) => fetchJson(`${root}/conversations/${id}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title }),
  }),
  remove: (id: string) => fetchJson(`${root}/conversations/${id}`, { method: 'DELETE' }),
}

export type StreamEvent =
  | { name: 'thinking'; data: { round: number } }
  | { name: 'text'; data: { delta: string } }
  | { name: 'tool_start'; data: ToolStep }
  | { name: 'tool_result'; data: ToolStep }
  | { name: 'done'; data: { stop: string; usage: Usage } }
  | { name: 'error'; data: { message: string } }

/** Split a server-sent event buffer into complete events and the unfinished rest. */
export function parseEvents(buffer: string): { events: StreamEvent[]; rest: string } {
  const blocks = buffer.split('\n\n')
  const rest = blocks.pop() ?? ''
  const events = blocks.flatMap(block => {
    const lines = block.split('\n')
    const name = lines.find(line => line.startsWith('event: '))?.slice(7)
    const data = lines.find(line => line.startsWith('data: '))?.slice(6)
    return name && data ? [{ name, data: JSON.parse(data) } as StreamEvent] : []
  })
  return { events, rest }
}

/** Ask or retry. The server stops working on the answer when `signal` aborts the request. */
export async function ask(id: string, body: { text?: string; retry?: boolean; provider: string; model: string }, signal: AbortSignal, onEvent: (event: StreamEvent) => void) {
  const response = await fetchApi(`${root}/conversations/${id}/messages`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal,
  })
  if (!response.ok || !response.body) await readJson(response, status => `Request failed: ${status}`, signal)
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) return
    const parsed = parseEvents(buffer + value)
    buffer = parsed.rest
    parsed.events.forEach(onEvent)
  }
}

// Settings (administrator)
export type AiSettings = {
  chat_enabled: boolean; mcp_enabled: boolean
  providers: Record<string, { enabled: boolean; base_url: string | null; models: string[]; local: boolean }>
  default_provider: string | null; default_model: string | null; retention_days: number; max_tool_calls: number; max_output_tokens: number
  max_turn_tokens: number; mcp_calls_per_minute: number; allowed_providers: string[]
}
export type Disclosure = { id: string; name: string; classification: string; note: string | null; terms: string | null }
export type SettingsDocument = { settings: AiSettings; disclosure: Disclosure[]; status: Status }
export type Token = {
  id: string; name: string; channel: 'external' | 'local'; scope: 'metadata' | 'data' | 'sql'; created_at: string; expires_at: string | null
  last_used_at: string | null; revoked_at: string | null; token?: string
}
export type AuditEntry = { id: number; at: string; client: string; tool: string; arguments: string; ok: number; error: string | null; elapsed_ms: number; withheld: string }

const write = <T>(path: string, method: string, body?: unknown) => adminJson<T>(`${root}/${path}`, {
  method, ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
})
export const aiAdmin = {
  settings: () => fetchJson<SettingsDocument>(`${root}/settings`),
  save: (settings: AiSettings) => write<SettingsDocument>('settings', 'PUT', settings),
  test: (provider: string, model?: string) => write<{ models: number; answered?: boolean; tool_calling?: boolean }>(`providers/${provider}/test`, 'POST', { model }),
  tokens: () => write<{ tokens: Token[] }>('tokens', 'GET'),
  createToken: (request: { name: string; channel: string; scope: string; expires_days: number | null }) => write<Token>('tokens', 'POST', request),
  revoke: (id: string) => write<{ ok: true }>(`tokens/${id}`, 'DELETE'),
  audit: () => write<{ entries: AuditEntry[] }>('audit', 'GET'),
}
