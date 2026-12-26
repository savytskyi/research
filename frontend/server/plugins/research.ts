/** The optional `aiResearch` block of a plugin manifest: declarative, so a plugin adds no code to the AI process. */
import type { PluginResearch, PluginResearchParam } from '../../shared/plugins.ts'

const slug = /^[a-z][a-z0-9-]{0,40}$/
const paramName = /^[a-zA-Z][a-zA-Z0-9_]{0,40}$/
const endpoint = /^[a-zA-Z0-9_-]{1,100}(?:\/[a-zA-Z0-9_-]{1,100}){0,4}$/
// Used by the core to narrow every plugin answer.
const reserved = ['path', 'filters', 'fields', 'order_by', 'descending', 'limit', 'offset']

const text = (value: unknown, limit: number): value is string => typeof value === 'string' && value.trim().length > 0 && value.length <= limit
const optionalText = (value: unknown, limit: number) => value === undefined || text(value, limit)
const texts = (value: unknown, count: number, limit: number): value is string[] =>
  Array.isArray(value) && value.length <= count && value.every(item => text(item, limit))
const record = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)
const textRecord = (value: unknown, limit: number) => value === undefined ||
  (record(value) && Object.keys(value).length <= 60 && Object.entries(value).every(([key, item]) => text(key, 80) && text(item, limit)))

function check(valid: unknown, what: string): asserts valid {
  if (!valid) throw new Error(`Invalid plugin research ${what}`)
}

function params(value: unknown): Record<string, PluginResearchParam> {
  check(record(value) && Object.keys(value).length <= 16, 'parameters')
  return Object.fromEntries(Object.entries(value).map(([name, spec]) => {
    check(paramName.test(name) && !reserved.includes(name) && record(spec), `parameter ${name}`)
    const { type, description, required, enum: choices } = spec
    check(['string', 'integer', 'number', 'boolean'].includes(type as string) && optionalText(description, 300)
      && (required === undefined || typeof required === 'boolean')
      && (choices === undefined || (type === 'string' && texts(choices, 40, 80) && choices.length > 0)), `parameter ${name}`)
    return [name, { type, description, required, enum: choices } as PluginResearchParam]
  }))
}

function unique<T extends { id: string }>(items: T[]) {
  check(new Set(items.map(item => item.id)).size === items.length, 'IDs')
  return items
}

export function readResearch(value: unknown): PluginResearch {
  check(record(value), 'block')
  const { datasets = [], tools = [] } = value
  check(Array.isArray(tools) && tools.length <= 24 && Array.isArray(datasets) && datasets.length <= 24, 'block')
  const readTools = unique(tools.map((tool: unknown) => {
    check(record(tool) && typeof tool.id === 'string' && slug.test(tool.id), 'tool')
    const { id, description, path, include, providers = [], fixed, metadata, notes, page } = tool
    check(text(description, 1000) && typeof tool.endpoint === 'string' && endpoint.test(tool.endpoint) && optionalText(path, 200)
      && (include === undefined || texts(include, 16, 100))
      && texts(providers, 20, 60) && textRecord(fixed, 200) && (metadata === undefined || typeof metadata === 'boolean')
      && (notes === undefined || texts(notes, 10, 500)) && optionalText(page, 200), `tool ${id}`)
    return { id, description, endpoint: tool.endpoint, path, include, providers, params: params(tool.params ?? {}), fixed, metadata, notes, page } as PluginResearch['tools'][number]
  }))
  const readDatasets = unique(datasets.map((dataset: unknown) => {
    check(record(dataset) && typeof dataset.id === 'string' && slug.test(dataset.id), 'dataset')
    const { id, name, description, domain, frequency, providers = [], units, columns, notes, page } = dataset
    const used = dataset.tools ?? []
    check(text(name, 160) && text(description, 1000) && optionalText(domain, 40) && optionalText(frequency, 80)
      && texts(providers, 20, 60) && textRecord(units, 80) && textRecord(columns, 300) && (notes === undefined || texts(notes, 10, 500))
      && optionalText(page, 200) && texts(used, 24, 41) && used.every(tool => readTools.some(item => item.id === tool)), `dataset ${id}`)
    return { id, name, description, domain, frequency, providers, units, columns, notes, page, tools: used } as PluginResearch['datasets'][number]
  }))
  return { datasets: readDatasets, tools: readTools }
}
