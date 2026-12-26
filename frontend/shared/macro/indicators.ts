import { liquidityProviderSeries } from './liquidity.ts'
import { cliCodes, cycleFredCodes } from './cycles.ts'
import type { Country, EnergySeries } from '../types/energy.ts'

export const treasuryMaturities = [
  { id: 'DGS3MO', months: 3 },
  { id: 'DGS2', months: 24 },
  { id: 'DGS5', months: 60 },
  { id: 'DGS10', months: 120 },
  { id: 'DGS30', months: 360 },
] as const

export const rateDifferential = ['DFF', 'ECBDFR'] as const

const oecdTenYear = [
  'IRLTLT01USM156N',
  'IRLTLT01JPM156N',
  'IRLTLT01GBM156N',
  'IRLTLT01CAM156N',
  'IRLTLT01AUM156N',
  'IRLTLT01CHM156N',
  'IRLTLT01DEM156N',
  'IRLTLT01FRM156N',
  'IRLTLT01ITM156N',
  'IRLTLT01ESM156N',
  'IRLTLT01KRM156N',
  'IRLTLT01MXM156N',
  'IRLTLT01ZAM156N',
  'IRLTLT01SEM156N',
  'IRLTLT01NLM156N',
  'IRLTLT01PLM156N'
]
const bisEffectiveFx = [
  'RBUSBIS',
  'RBJPBIS',
  'RBGBBIS',
  'RBCABIS',
  'RBAUBIS',
  'RBCHBIS',
  'RBDEBIS',
  'RBFRBIS',
  'RBITBIS',
  'RBESBIS',
  'RBKRBIS',
  'RBBRBIS',
  'RBCNBIS',
  'RBINBIS',
  'RBMXBIS',
  'RBZABIS',
  'RBSEBIS',
  'RBNLBIS',
  'RBPLBIS',
  'RBXMBIS'
]
const oecdUnemployment = ['LRHUTTTTJPM156S', 'LRHUTTTTGBM156S', 'LRHUTTTTCAM156S', 'LRHUTTTTAUM156S', 'LRHUTTTTKRM156S', 'LRHUTTTTMXM156S']
const newSpotRates = [
  'DEXCHUS',
  'DEXINUS',
  'DEXBZUS',
  'DEXMXUS',
  'DEXKOUS',
  'DEXSFUS',
  'DEXTAUS',
  'DEXSIUS',
  'DEXMAUS',
  'DEXTHUS',
  'DEXSDUS',
  'DEXNOUS',
  'DEXUSNZ'
]
const realGdp = ['NGDPRSAXDCJPQ', 'NGDPRSAXDCGBQ', 'NGDPRSAXDCCAQ', 'NGDPRSAXDCAUQ', 'NGDPRSAXDCKRQ', 'NGDPRSAXDCBRQ', 'NGDPRSAXDCMXQ', 'NGDPRSAXDCZAQ']

const ecbMaturities = treasuryMaturities.map(({ months }, index) => ({
  months, id: `YC.B.U2.EUR.4F.G_N_C.SV_C_YM.SR_${['3M', '2Y', '5Y', '10Y', '30Y'][index]}`,
}))
export const yieldCurves = [
  { id: 'us', title: 'U.S. Treasury constant maturity yields', source: 'Federal Reserve Board', maturities: [
    { id: 'DGS1MO', months: 1 }, { id: 'DGS6MO', months: 6 }, { id: 'DGS1', months: 12 },
    { id: 'DGS3', months: 36 }, { id: 'DGS7', months: 84 }, { id: 'DGS20', months: 240 }, ...treasuryMaturities
  ].sort((a, b) => a.months - b.months) },
  { id: 'ea', title: 'Euro area government bond spot yields (all ratings)', source: 'ECB', maturities: ecbMaturities },
]
export const sovereignYields = oecdTenYear
export const bisPolicyRate = 'WS_CBPOL'
const ecbSurvey = 'SPF.Q.U2.HICP.POINT.LT.Q.AVG'
const eu = {
  inflation: ['hicp', 'hicp_legacy'],
  employment: ['une_rt_m'],
  growth: ['real_gdp'],
  activity: ['real_consumption', 'sts_inpr_m', 'sts_trtu_m', 'prc_hpi_q', 'consumer_confidence'],
  finance: ['gov_10q_ggdebt'],
  rates: ['irt_lt_mcby_m'],
}
const cotMeasures = {
  open_interest: 'Open interest',
  leveraged_net: 'Leveraged funds net',
  asset_manager_net: 'Asset manager net',
  dealer_net: 'Dealer net',
  other_reportable_net: 'Other reportables net',
  nonreportable_net: 'Nonreportables net',
  leveraged_long: 'Leveraged funds long',
  leveraged_short: 'Leveraged funds short',
  asset_manager_long: 'Asset manager long',
  asset_manager_short: 'Asset manager short',
  dealer_long: 'Dealer long',
  dealer_short: 'Dealer short',
  other_reportable_long: 'Other reportables long',
  other_reportable_short: 'Other reportables short',
  nonreportable_long: 'Nonreportables long',
  nonreportable_short: 'Nonreportables short',
}
const cotCodes = ['tff_fx', 'tff_equity_es', 'tff_equity_nq', 'tff_equity_rty']
  .flatMap(market => Object.keys(cotMeasures).map(measure => `${market}/${measure}`))

export const dashboards = {
  inflation: {
    title: 'Inflation',
    subtitle: 'Consumer prices, harmonised European inflation and inflation expectations.',
    indicators: ['CPIAUCSL', 'CPILFESL', 'PCEPI', 'PCEPILFE', 'FP.CPI.TOTL.ZG', ...eu.inflation, 'T5YIE', 'T10YIE', 'T30YIEM', 'T5YIFR', ecbSurvey],
    sources: ['us_macro', 'publisher_vintages', 'world_bank', 'eurostat', 'ecb'],
  },
  employment: {
    title: 'Employment',
    subtitle: 'Unemployment, U.S. nonfarm payrolls and internationally comparable ILO estimates.',
    indicators: ['UNRATE', 'PAYEMS', 'ICSA', 'SL.UEM.TOTL.ZS', 'SL.EMP.TOTL.SP.ZS', ...eu.employment, ...oecdUnemployment],
    sources: ['us_macro', 'world_bank', 'eurostat', 'oecd_macro'],
  },
  growth: {
    title: 'Growth',
    subtitle: 'Quarterly real GDP and annual growth across countries and regions.',
    indicators: ['NY.GDP.MKTP.KD.ZG', 'GDPC1', 'NY.GDP.MKTP.KD', 'NY.GDP.PCAP.KD', ...eu.growth, ...realGdp],
    sources: ['us_macro', 'world_bank', 'eurostat', 'imf_macro'],
  },
  activity: {
    title: 'Activity & demand',
    subtitle: 'Manufacturing, retail sales, household consumption and housing.',
    indicators: [
      'INDPRO',
      'GACDISA066MSFRBNY',
      'RSAFS',
      'HOUST',
      'NV.IND.MANF.KD.ZG',
      'NE.CON.PRVT.KD',
      'NE.CON.PRVT.KD.ZG',
      'NE.GDI.FTOT.KD.ZG',
      ...eu.activity
    ],
    sources: ['us_macro', 'world_bank', 'eurostat'],
  },
  'finance-trade': {
    title: 'Money, public finance & trade',
    subtitle: 'Money supply, private-sector credit, government debt and trade as a share of GDP.',
    indicators: ['M2SL', 'FS.AST.PRVT.GD.ZS', 'GC.DOD.TOTL.GD.ZS', 'NE.TRD.GNFS.ZS', ...eu.finance,
      'FM.LBL.BMNY.GD.ZS', 'FM.LBL.BMNY.ZG', 'FD.AST.PRVT.GD.ZS', 'GC.NLD.TOTL.GD.ZS', 'GC.REV.XGRT.GD.ZS',
      'BN.CAB.XOKA.GD.ZS', 'NE.EXP.GNFS.ZS', 'NE.IMP.GNFS.ZS'],
    sources: ['us_macro', 'world_bank', 'eurostat'],
  },
  rates: {
    title: 'Rates & spreads',
    subtitle: 'Central bank policy rates, government bond yields, real yields and credit spreads.',
    indicators: ['DGS10', 'DFF', 'SOFR', 'IORB', 'RRPONTSYAWARD', 'DFEDTARU', 'DFEDTARL', 'ECBDFR', ...yieldCurves[0].maturities.map(item => item.id), 'DTB3', 'T10Y2Y', 'DFII10', 'BAMLH0A0HYM2',
      bisPolicyRate, ...sovereignYields, ...eu.rates, ...ecbMaturities.map(item => item.id), 'DFII5', 'DFII20', 'DFII30', 'FR.INR.RINR'],
    sources: ['us_macro', 'eurostat', 'world_bank', 'bis', 'ecb', 'oecd_macro'],
  },
  currencies: {
    title: 'Exchange rates',
    subtitle: 'Major and emerging-market spot rates, historical returns and trade-weighted indices.',
    indicators: ['DTWEXBGS', 'DEXUSEU', 'DEXJPUS', 'DEXUSUK', 'DEXCAUS', 'DEXSZUS', 'DEXUSAL', 'DTWEXAFEGS', 'DTWEXEMEGS', ...newSpotRates, ...bisEffectiveFx],
    sources: ['us_macro', 'bis'],
  },
  positioning: {
    title: 'Currency and equity-index positioning',
    subtitle: 'CFTC Traders in Financial Futures, futures-only positions by trader category.',
    indicators: cotCodes,
    sources: ['cftc_fx'],
  },
}

export type Dashboard = keyof typeof dashboards
export type MacroSeries = Pick<EnergySeries, 'id' | 'source' | 'source_series_id' | 'country' | 'region' | 'title' |
  'commodity' | 'product' | 'metric' | 'frequency' | 'unit' | 'scope' | 'metadata' | 'publisher_vintage_records' | 'sync_status'>
export type MacroCatalog = {
  generation: number | null
  countries: Country[]
  series: MacroSeries[]
}

const indicators = new Set([
  ...Object.values(dashboards).flatMap(dashboard => dashboard.indicators),
  ...yieldCurves[0].maturities.map(item => item.id),
  ...rateDifferential,
  ...cycleFredCodes,
])

const eurostat = Object.values(eu).flat()
const ecb = [ecbSurvey, ...ecbMaturities.map(item => item.id)]
const worldBank = [...indicators].filter(id => id.includes('.') && !ecb.includes(id))
const oecd = [...sovereignYields, ...oecdUnemployment, ...Object.values(cliCodes)]
const nonFred = new Set([...eurostat, ...ecb, ...worldBank, bisPolicyRate, ...cotCodes])
const agencySeries = {
  'U.S. Bureau of Labor Statistics': ['CPIAUCSL', 'CPILFESL', 'UNRATE', 'PAYEMS'],
  'U.S. Bureau of Economic Analysis': ['GDPC1', 'PCEPI', 'PCEPILFE'],
  'U.S. Census Bureau': ['RSAFS', 'HOUST', 'PERMIT', 'AMTMNO', 'BUSINV', 'REV000000APSA'],
  'U.S. Department of Labor': ['ICSA'],
}
const publisherOnlyCodes = new Set(Object.values(agencySeries).flat())
const usPublisherSeries: Record<string, string[]> = {
  ...agencySeries,
  'Federal Reserve Board': [
    'M2SL', 'DGS3MO', 'DGS2', 'DGS5', 'DGS10', 'DGS30', 'DFF', 'DFEDTARU', 'DEXUSEU',
    'DEXJPUS', 'DEXUSUK', 'DEXCAUS', 'DEXSZUS', 'DEXUSAL', 'DTWEXAFEGS', 'DTWEXEMEGS', 'DTWEXBGS', 'INDPRO',
    'DTB3', 'DFII10', 'DEXCHUS', 'DEXINUS', 'DEXBZUS', 'DEXMXUS', 'DEXKOUS', 'DEXSFUS', 'DEXTAUS',
    'DEXSIUS', 'DEXMAUS', 'DEXTHUS', 'DEXSDUS', 'DEXNOUS', 'DEXUSNZ', 'DFII5', 'DFII20', 'DFII30',
    'IPMAN', 'WALCL', 'WRBWFRBL', 'WDTGAL', 'WSHOSHO', 'TREAST', 'WSHOMCB', 'WSHOFADSL', 'WLCFLPCL',
    'M1SL', 'TOTLL', 'DPSACBW027SBOG', 'DRTSCILM', 'DCPF3M', 'IORB', 'DGS1MO', 'DGS6MO', 'DGS1',
    'DGS3', 'DGS7', 'DGS20', 'DFEDTARL',
  ],
  'New York Fed': [
    'GACDISA066MSFRBNY', 'RRPONTSYD', 'SOFR', 'RRPONTSYAWARD',
  ],
  'Savytskyi Research': [
    'T10Y2Y', 'T10YIE', 'T5YIE', 'T30YIEM', 'T10Y3M', 'T5YIFR',
  ],
}

export function currentMacroSeries(series: MacroSeries[]) {
  const published = new Set([...publisherOnlyCodes, ...series.filter(item => item.source !== 'FRED')
    .map(item => item.source_series_id)])
  return series.filter(item => item.source !== 'FRED' || !published.has(item.source_series_id))
}

export const macroProviderSeries = {
  ...usPublisherSeries,
  FRED: [...new Set([...indicators].filter(id => !nonFred.has(id)).concat(liquidityProviderSeries.FRED))],
  'World Bank': worldBank,
  Eurostat: eurostat,
  BIS: [bisPolicyRate, ...bisEffectiveFx, ...liquidityProviderSeries.BIS],
  ECB: ['ECBDFR', ...ecb, ...liquidityProviderSeries.ECB],
  OECD: oecd,
  IMF: realGdp,
  'CFTC TFF': cotCodes,
}

const comparisonGroups = [
  ['oecd-sovereign-yield', sovereignYields], ['effective-exchange-rate', bisEffectiveFx],
  ['oecd-unemployment', oecdUnemployment], ['oecd-cli', Object.values(cliCodes)],
] as const

export function indicatorGroup(code: string) {
  return comparisonGroups.find(([, codes]) => codes.includes(code))?.[0] ?? code
}

export function indicatorTitle(series: MacroSeries) {
  return series.source === 'CFTC TFF' && series.source_series_id.startsWith('tff_fx/')
    ? cotMeasures[series.source_series_id.split('/')[1] as keyof typeof cotMeasures] ?? series.title
    : series.title
}

export function macroSeries(series: EnergySeries) {
  return Object.entries(macroProviderSeries).some(([provider, ids]) =>
    series.source === provider && ids.includes(series.source_series_id)) &&
    (series.summary?.latest_value != null || series.sync_status === 'retired')
}
