// Shape of /api/south-america-crude-exports (server/southAmericaCrude.ts). Volumes are kb/d; the panel shows mb/d.
import type { MonthRow, SourceKey, Summary } from '../lib/southAmericaCrude'

export type SouthAmericaCrudeInput = {
  name: string
  path: string
  /** File modification time (ISO) or null when the file is absent. */
  modified: string | null
  /** Comtrade only: the newest stored period with a usable export record. */
  newestPeriod?: string | null
}

export type SouthAmericaCrudeExports = {
  title: string
  unit: 'kb/d'
  /** Always false: JODI and Comtrade report all crude exports (sea, pipeline, river, road), not seaborne only. */
  seaborne: false
  rows: MonthRow[]
  summary: Summary
  sources: Record<SourceKey, string>
  inputs: SouthAmericaCrudeInput[]
  notes: string[]
  generatedAt: string
}
