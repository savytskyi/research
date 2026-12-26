import type { ResearchConfig } from './quantlabResearch.ts'

/** What a chart shows. Plugins receive it unchanged. */
export type ResearchContext = { chart: string; instrument?: string; timeframe?: string; [key: string]: string | undefined }
export type ResearchAction = { label: string; config: Partial<ResearchConfig> & { signal: string } }

/** Technical research for the instrument and bars of a price chart. */
export function technicalActions(instrument: string, timeframe: string): ResearchAction[] {
  const shared = { instruments: [instrument], timeframes: [timeframe] }
  return [
    { label: 'Bullish MACD crossover', config: { ...shared, signal: 'technical.macd_cross', params: { direction: 'up' } } },
    { label: 'RSI ranges', config: { ...shared, mode: 'feature', signal: 'technical.rsi' } },
    { label: 'Ichimoku cloud break', config: { ...shared, signal: 'technical.ichimoku_cloud_break', params: { direction: 'up' } } },
  ]
}

const spans: [number, string][] = [[1, '1m'], [5, '5m'], [15, '15m'], [30, '30m'], [60, '1h'], [120, '2h'], [240, '4h'], [1440, '1d'], [10080, '1w']]
/** The longest research timeframe that is not coarser than the bars of a chart. */
export const chartTimeframe = (milliseconds: number) => spans.filter(([minutes]) => minutes * 60_000 <= milliseconds).at(-1)?.[1] ?? '1m'

/** WTI is the only market with registered positioning. */
export function positioningActions(market: string): ResearchAction[] {
  if (market !== 'wti') return []
  return [{ label: 'Managed money positioning and WTI', config: {
    mode: 'feature', signal: 'cftc.managed_money', params: { measure: 'net_share' }, instruments: ['futures:CL'], timeframes: [],
  } }]
}

const reports: Record<string, { product: string; instrument: string; label: string }> = {
  'crude-stocks': { product: 'crude', instrument: 'futures:CL', label: 'crude inventory changes and WTI' },
  gasoline: { product: 'gasoline', instrument: 'futures:CL', label: 'gasoline inventory changes and WTI' },
  distillates: { product: 'distillate', instrument: 'futures:CL', label: 'distillate inventory changes and WTI' },
  'gas-storage': { product: 'natural_gas', instrument: 'futures:NG', label: 'gas storage changes and Henry Hub' },
}

/** The price response to a weekly EIA stock report, or nothing for other series. */
export function inventoryActions(slug: string): ResearchAction[] {
  const report = reports[slug]
  if (!report) return []
  return [{ label: `EIA ${report.label}`, config: {
    mode: 'feature', signal: 'eia.inventory_change', params: { product: report.product }, instruments: [report.instrument], timeframes: [],
  } }]
}
