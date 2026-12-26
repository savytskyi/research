import type { OhlcvDataset } from '@savytskyi/charts/core/types'

export type PriceBars = Record<'open' | 'high' | 'low' | 'close' | 'volume', (number | null)[]> & {
  instrument: string; timeframe: string; start: string[]; end: string[]; contract: (string | null)[]; provenance: { source?: string }
}
export type PriceMark = { at: string; label: string; detail: string }

/** Stored bars as a chart, with marks on the bars that hold the given instants. */
export function barsDataset(bars: PriceBars, title: string, marks: PriceMark[]): OhlcvDataset {
  const daily = bars.timeframe === '1d' || bars.timeframe === '1w'
  // Daily bars are drawn on their session date, as elsewhere in the application.
  const time = daily ? bars.end.map(end => Date.parse(new Date(Date.parse(end) - 1).toISOString().slice(0, 10))) : bars.start.map(start => Date.parse(start))
  const events = marks.flatMap(({ at, label, detail }) => {
    const instant = Date.parse(at)
    const marked = daily ? time[bars.end.findIndex(end => Date.parse(end) > instant)] : instant
    return marked === undefined || Number.isNaN(marked) ? [] : [{ time: marked, label, detail }]
  })
  return {
    kind: 'ohlcv', time, open: bars.open, high: bars.high, low: bars.low, close: bars.close, volume: bars.volume.some(value => value !== null) ? bars.volume : null,
    meta: { id: `${bars.instrument}:${bars.timeframe}:${marks[0]?.at ?? ''}`, title, source: bars.provenance.source ?? '', unit: '',
      frequency: daily ? 'daily' : 'intraday', calendar: 'trading', timeBasis: daily ? 'period' : 'instant', timezone: 'UTC' },
    events,
  }
}
