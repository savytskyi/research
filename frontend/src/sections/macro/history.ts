import type { Transform } from '@savytskyi/charts/core/align'
import { CHART_CONFIG_VERSION } from '@savytskyi/charts/core/config'
import { resolveTimeseries } from '@savytskyi/charts/core/resolve'
import { energyToDataset } from '../../charts/data/sources.ts'
import type { EnergyHistory, EnergyPoint } from '../../../shared/types/energy.ts'

import { indicatorGroup, type MacroSeries } from '../../../shared/macro/indicators.ts'

export const geography = (series: MacroSeries) => series.country || series.region || ''

export function comparable(left: MacroSeries, right: MacroSeries) {
  return left.source === right.source && left.source !== 'CFTC TFF' &&
    indicatorGroup(left.source_series_id) === indicatorGroup(right.source_series_id) &&
    left.frequency === right.frequency && left.unit === right.unit &&
    (left.source_series_id === right.source_series_id ? left.scope === right.scope : left.source === 'FRED') &&
    left.metric === right.metric && left.product === right.product && left.commodity === right.commodity &&
    left.metadata.world_bank_source_id === right.metadata.world_bank_source_id &&
    left.metadata.edition === right.metadata.edition &&
    left.metadata.fred_seasonal_adjustment === right.metadata.fred_seasonal_adjustment
}

const calendarDaily = new Set(['DFF', 'DFEDTARU', 'DFEDTARL', 'IORB', 'ECBDFR', 'policy-differential'])

export function macroTimeseries(inputs: Array<{ label: string; history: EnergyHistory; axis?: 'left' | 'right' }>, transform: Transform = 'level') {
  const datasets = inputs.map(({ label, history }) => {
    const trading = history.meta.frequency === 'daily' && !calendarDaily.has(history.meta.source_series_id)
    // Market series can explicitly report no quote on a holiday. The shared
    // trading calendar handles breaks between actual quotes.
    const points = trading ? history.points.filter(point => point.value != null) : history.points
    const dataset = energyToDataset({ ...history, points })
    return { ...dataset, meta: { ...dataset.meta, title: label, calendar: trading ? 'trading' as const : 'continuous' as const } }
  })
  return resolveTimeseries({
    version: CHART_CONFIG_VERSION, id: 'macro', kind: 'timeseries', title: 'Macro history', range: 'MAX',
    series: datasets.map((dataset, index) => ({ dataset: dataset.meta.id, label: dataset.meta.title, axis: inputs[index].axis, transform })),
  }, new Map(datasets.map(dataset => [dataset.meta.id, dataset])), null)
}

export function rateDifference(left: EnergyPoint[], right: EnergyPoint[]): EnergyPoint[] {
  const other = new Map(right.map(point => [point.date, point.value]))
  return left.filter(point => other.has(point.date)).map(({ date, value }) => {
    const peer = other.get(date)
    return { date, value: value != null && peer != null ? value - peer : null }
  })
}

export function matchingCurveDates(histories: EnergyPoint[][]): string[] {
  const [first, ...others] = histories.map(points => new Set(points.filter(point => point.value != null).map(point => point.date)))
  return first ? [...first].filter(date => others.every(dates => dates.has(date))) : []
}
