// Dataset adapters: the only place that knows API payload shapes. Each adapter owns one ID namespace and returns
// engine-neutral datasets (core/types.ts). Charts never open files or databases; they call the dashboard API through
// these adapters. New sources (DuckDB-backed endpoints, macro, crypto, order books) register another adapter.

import type { ChartDataset } from '@savytskyi/charts/core/types'
import { fetchJson } from '../../lib/http.ts'

export interface DatasetDescriptor {
  id: string
  title: string
  /** 'series' datasets feed line/area/bar/heatmap charts; 'ohlcv' also feeds candlesticks; 'curve' feeds curve charts. */
  kind: 'series' | 'ohlcv' | 'curve'
  source: string
  unit: string
  frequency: string
  /** Free-text hints used by search (country, product, metric). */
  tags?: string[]
}

export interface DatasetAdapter {
  /** ID prefix before the first ':'. */
  namespace: string
  load(nativeId: string, signal?: AbortSignal): Promise<ChartDataset>
}

const registry = new Map<string, DatasetAdapter>()

export function registerAdapter(adapter: DatasetAdapter): void {
  registry.set(adapter.namespace, adapter)
}

export function splitId(id: string): { namespace: string; nativeId: string } {
  const at = id.indexOf(':')
  if (at <= 0) throw new Error(`Dataset ID ${id} has no namespace`)
  return { namespace: id.slice(0, at), nativeId: id.slice(at + 1) }
}

export async function loadDataset(id: string, signal?: AbortSignal): Promise<ChartDataset> {
  const { namespace, nativeId } = splitId(id)
  const adapter = registry.get(namespace)
  if (!adapter) throw new Error(`No data adapter for ${namespace}`)
  return adapter.load(nativeId, signal)
}

/** Shared fetch: JSON, an error message from the body when present, abortable. */
export async function getJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  return fetchJson(url, { signal })
}
