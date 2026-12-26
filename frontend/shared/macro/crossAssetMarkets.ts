export const markets = {
  cl_m1: 'WTI crude futures (CL)', ng_m1: 'Henry Hub natural gas futures (NG)',
  wti_spot: 'WTI Cushing spot (EIA)', gas_spot: 'Henry Hub natural gas spot (EIA)',
  gc_m1: 'Gold futures (GC)', si_m1: 'Silver futures (SI)',
  gld: 'Gold ETF (GLD)', slv: 'Silver ETF (SLV)',
  spy: 'S&P 500 ETF (SPY)', qqq: 'Nasdaq-100 ETF (QQQ)',
  ief: '7–10 year Treasury ETF (IEF)', tlt: '20+ year Treasury ETF (TLT)',
  eurusd: 'EUR/USD', usdjpy: 'USD/JPY', gbpusd: 'GBP/USD', usdcad: 'USD/CAD', usdchf: 'USD/CHF', audusd: 'AUD/USD',
  btc_usd: 'Bitcoin (BTC/USD)', eth_usd: 'Ethereum (ETH/USD)',
}

const energyMarkets = new Set(['wti_spot', 'gas_spot', 'eurusd', 'usdjpy', 'gbpusd', 'usdcad', 'usdchf', 'audusd'])

const equityMarkets = new Set(['gld', 'slv', 'spy', 'qqq', 'ief', 'tlt'])

export const isEquityMarket = (instrument: string) => equityMarkets.has(instrument)
export const isEnergyMarket = (instrument: string) => energyMarkets.has(instrument)

export type MarketReturns = {
  instrument: string
  label: string
  basis: string
  generation?: number
  through: string
  points: [date: string, value: number | null][]
}
