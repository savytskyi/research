import type { MarketEvent } from './events.ts'

type HourCoverage = { observedHours: number; expectedHours: number; average: number | null }
export type GenerationContext = {
  daily: { date: string; value: number | null; observedHours: number; priorYear: number | null }[]
  hourly: {
    date: string
    value: number | null
    average7d: number | null
    average30d: number | null
    seasonalBaseline: number | null
  }[]
  latest: {
    date: string
    value: number
    ageHours: number
    windows: Record<'24h' | '7d' | '30d', HourCoverage>
    priorYearWindow: HourCoverage
    yoy: number | null
    seasonal: { baseline: number | null; anomaly: number | null; observedHours: number }
  } | null
}

export type MonthlyGasSeries = {
  id: string; label: string; code: string; group: 'terminal' | null; unavailable: boolean
  points: { date: string; value: number | null }[]
}

export type NaturalGasBalance = {
  regionalStorage: {
    generation: number | null
    incomplete: string[]
    series: { id: string; label: string }[]
    points: ({ date: string } & Record<string, number | string | null>)[]
  }
  generation: GenerationContext['daily']
  generationHourly: GenerationContext['hourly']
  generationLatest: GenerationContext['latest']
  balance: MonthlyGasSeries[]
  balanceMonth: string | null
  benchmarks: { date: string; henry_hub: number | null; europe: number | null; japan_lng: number | null }[]
  errors: Record<'regionalStorage' | 'generation' | 'balance' | 'benchmarks', string | null>
}

export type GasReportMove = {
  date: string
  dailyContract: string | null
  intradayContract: string | null
  closeChange: number | null
  change15m: number | null
}

export type GasReport = {
  priceError: string | null
  storageThrough: string | null
  rows: {
    event: MarketEvent
    seasonalChange: number | null
    stockDeviation: number | null
    moves: GasReportMove | null
  }[]
}
