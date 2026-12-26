import type { EnergyFrequency, EnergyHistory, EnergyPoint } from '../types/energy.ts'
import { numericPoints } from './cycles.ts'

export const reserveBanks = [
  { code: 'US', currency: 'USD', name: 'Federal Reserve' },
  { code: 'XM', currency: 'EUR', name: 'Eurosystem' },
  { code: 'JP', currency: 'JPY', name: 'Bank of Japan' },
  { code: 'CN', currency: 'CNY', name: 'People’s Bank of China' },
  { code: 'GB', currency: 'GBP', name: 'Bank of England' },
]

export const bankAssetCode = (code: string, currency: string, usd = false) =>
  `WS_CBTA.M.${code}.B.${usd && code !== 'US' ? 'USD._Z' : `XDC.${currency}`}.B`

export const globalCreditCode = (currency: string, growth = false) =>
  `WS_GLI.Q.${currency}.3P.N.A.I.B.${growth ? '771' : currency}`

export const ecbMoneyCode = (aggregate: 'M1' | 'M2', growth = false) =>
  `BSI.M.U2.Y.V.${aggregate}0.X.${growth ? 'I.U2.2300.Z01.A' : '1.U2.2300.Z01.E'}`

export const fedBalance = ['WALCL', 'WRBWFRBL', 'WDTGAL', 'RRPONTSYD', 'WSHOSHO', 'TREAST', 'WSHOMCB', 'WSHOFADSL', 'WLCFLPCL']
export const fedProxyInputs = ['WALCL', 'WDTGAL', 'RRPONTSYD']
export const ecbPurchaseProgrammes = ['PSPP', 'CSPP', 'CBPP3', 'ABSPP'].flatMap(programme =>
  ['MNP', 'HLD'].map(measure => `OMO.M.I9.P.${programme}._Z.${measure}._Z.EUR`))
export const euroHoldings = 'ILM.W.U2.C.A070100.U2.EUR'
export const usBanking = ['TOTLL', 'DPSACBW027SBOG']
export const euroBanking = ['BSI.M.U2.N.A.A20.A.I.U2.2240.Z01.A', 'BSI.M.U2.N.A.L20.A.I.U2.2250.Z01.A']
export const usStress = ['NFCI', 'ANFCI', 'STLFSI4']
export const euroStress = 'CISS.D.U2.Z0Z.4F.EC.SS_CIN.IDX'
export const euroCost = 'MIR.M.U2.B.A2A.A.R.A.2240.EUR.P'
export const borrowing = ['CPFFM', 'BAMLH0A0HYM2', 'DRTSCILM', 'DCPF3M', 'DFII5', 'DFII10', 'DFII20', 'DFII30']

export const liquidityProviderSeries = {
  FRED: [...fedBalance, 'M1SL', ...usBanking, ...usStress, 'DRTSCILM', 'DCPF3M'],
  BIS: [...new Set(reserveBanks.flatMap(({ code, currency }) => [
    bankAssetCode(code, currency), bankAssetCode(code, currency, true),
  ])), ...['USD', 'EUR', 'JPY'].flatMap(currency => [globalCreditCode(currency), globalCreditCode(currency, true)])],
  ECB: [...(['M1', 'M2'] as const).flatMap(aggregate => [ecbMoneyCode(aggregate), ecbMoneyCode(aggregate, true)]),
    ...euroBanking, euroHoldings, euroStress, euroCost, ...ecbPurchaseProgrammes],
}

type Periods = readonly [number, number]
export const changeWindows: Partial<Record<EnergyFrequency, readonly [Periods, readonly [string, string]]>> = {
  daily: [[28, 91], ['4 weeks', '13 weeks']],
  weekly: [[4, 13], ['4 weeks', '13 weeks']],
  monthly: [[3, 12], ['3 months', '12 months']],
  quarterly: [[1, 4], ['1 quarter', '4 quarters']],
}

export function priorPeriod(date: string, frequency: EnergyFrequency, periods: number) {
  const prior = new Date(`${date}T00:00:00Z`)
  if (frequency === 'daily' || frequency === 'weekly') {
    prior.setUTCDate(prior.getUTCDate() - periods * (frequency === 'weekly' ? 7 : 1))
  } else {
    prior.setUTCMonth(prior.getUTCMonth() - periods * (frequency === 'quarterly' ? 3 : frequency === 'annual' ? 12 : 1))
  }
  return prior.toISOString().slice(0, 10)
}

function crossesUsM1Break(code: string, date: string, prior: string) {
  return code === 'M1SL' && date >= '2020-05-01' && prior < '2020-05-01'
}

export function changed(history: EnergyHistory, periods: number, relative = false): EnergyHistory {
  const { frequency, source_series_id: code, unit } = history.meta
  const values = new Map(numericPoints(history.points).map(point => [point.date, point.value]))
  return { ...history, meta: { ...history.meta, unit: relative ? '%' : unit === '%' ? 'pp' : unit },
    points: history.points.map(({ date, value }) => {
      const prior = priorPeriod(date, frequency, periods)
      const before = values.get(prior)
      const usable = value != null && before != null && !crossesUsM1Break(code, date, prior)
      return { date, value: usable ? relative ? before > 0 ? 100 * (value / before - 1) : null : value - before : null }
    }) }
}

export function netLiquidity(assets?: EnergyHistory, treasury?: EnergyHistory, repo?: EnergyHistory): EnergyHistory | null {
  if (!assets || !treasury || !repo ||
    assets.meta.unit !== 'million USD' || treasury.meta.unit !== 'million USD' || repo.meta.unit !== 'billion USD' ||
    assets.meta.frequency !== 'weekly' || treasury.meta.frequency !== 'weekly' || repo.meta.frequency !== 'daily') return null
  const cash = new Map(numericPoints(treasury.points).map(point => [point.date, point.value]))
  const reverseRepo = new Map(numericPoints(repo.points).map(point => [point.date, point.value]))
  return { ...assets, meta: { ...assets.meta, id: 'us-net-liquidity-proxy', title: 'U.S. net liquidity proxy',
      unit: 'billion USD', stale: [assets, treasury, repo].some(history => history.meta.stale) },
    points: assets.points.map(({ date, value }) => {
      const tga = cash.get(date)
      const rrp = reverseRepo.get(date)
      return { date, value: value != null && tga != null && rrp != null ? (value - tga) / 1000 - rrp : null }
    }) }
}

export function balanceGrowth(local: EnergyHistory, usd: EnergyHistory) {
  const usdChanges = new Map(numericPoints(changed(usd, 12, true).points).map(point => [point.date, point.value]))
  const lastCommon = numericPoints(changed(local, 12, true).points).reverse().find(point => usdChanges.has(point.date))
  if (!lastCommon) return null
  const translated = usdChanges.get(lastCommon.date)!
  return { date: lastCommon.date, native: lastCommon.value, usd: translated, fx: translated - lastCommon.value }
}

export function stressEpisodes(points: EnergyPoint[]) {
  const episodes: { start: string; end: string; peak: number }[] = []
  for (const { date, value } of points) {
    if (value == null || value <= 0) continue
    const previous = episodes.at(-1)
    if (previous?.end === priorPeriod(date, 'weekly', 1)) {
      previous.end = date
      previous.peak = Math.max(previous.peak, value)
    } else {
      episodes.push({ start: date, end: date, peak: value })
    }
  }
  return episodes.sort((a, b) => b.peak - a.peak)
}
