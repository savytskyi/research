// config/data_sources.json ids behind each navigation entry, for the change dots in the header
// (lib/changeIndicators.ts). Each list is the union of the sources its charts declare (<DataFreshness sources>,
// `sources` on Panel/PageHeader), so a tab or section shows a dot exactly when one of its charts does.
// tests/changeIndicators.test.ts scans the pages and fails when a chart uses a source missing here.

/** Tabs without a sub-navigation, keyed by the tab's link. Tabs with one take their dot from their sections. */
export const tabSources: Record<string, string[]> = {
  '/': ['baker_hughes', 'cftc_cot', 'cftc_cot_combined', 'eia_weekly', 'ice_cot', 'jodi', 'opec', 'options', 'portwatch', 'pricing', 'steo'],
  '/what-changed': ['cftc_cot', 'eia_weekly', 'jodi', 'nga', 'official_notices', 'opec', 'options', 'portwatch', 'pricing', 'steo'],
  '/oil-market': ['cftc_cot', 'eia_weekly', 'jodi', 'opec', 'pricing', 'steo'],
  '/inventories': ['anre', 'api_weekly', 'asian_oil', 'eia_petroleum', 'eia_weekly', 'eurostat', 'gacc', 'jodi', 'steo'],
  '/supply-demand': ['comtrade', 'eia_international', 'jodi', 'opec', 'steo'],
  '/risk': ['cftc_cot', 'eia_weekly', 'ibkr_futures', 'options'],
  '/market-structure': ['eia_weekly', 'ibkr_futures', 'ibkr_futures_history', 'jodi', 'pricing', 'steo'],
  '/signals': ['cftc_cot', 'eia_weekly', 'pricing'],
  // A stored research run (python -m backend.analytics.trading_signals.research build): new input data changes nothing until it is rerun.
  '/signals/research': [],
  '/physical': ['aramco', 'copernicus', 'firms', 'flare_context', 'gdacs', 'gfw', 'gulf_disruptions', 'nga', 'official_notices', 'portwatch'],
  '/tanker-activity': ['portwatch', 'tanker_activity'],
  '/gulf-flows': ['comtrade', 'eurostat', 'jodi', 'portwatch'],
  // CL / LO expiry charts (ibkr_futures, options) appear only on /catalysts/:id, whose reads are stored under that page.
  '/catalysts': ['baker_hughes', 'cftc_cot', 'eia_weekly', 'jodi', 'opec', 'pricing', 'steo'],
  '/events': ['eia_weekly'],
  '/event-studies': ['eia_weekly', 'pricing'],
  '/opec': ['opec', 'steo'],
  '/china-trade': ['gacc', 'jodi', 'mysteel'],
  '/china-products': ['mysteel'],
  '/pricing': ['ibkr_futures', 'ibkr_futures_history', 'options', 'pricing'],
  '/seasonality': ['ibkr_futures_history', 'pricing'],
  // Shared chart system demo and builder: configured charts do not take part in read tracking yet, never a dot.
  '/charts': [],
  '/charts/gallery': [],
  // Operational pages: no market data charts, never a dot.
  '/data-sources': [],
  '/storage': [],
  '/settings/application': [],
  '/settings/ai': [],
  '/data-recovery': []
}

const EIA_WEEKLY = ['eia_weekly']
const COT = ['cftc_cot', 'cftc_cot_combined', 'ice_cot']
const JODI = ['jodi']
const MODEL = ['baker_hughes', 'cftc_cot', 'eia_weekly', 'jodi', 'pricing', 'us_macro']

/** Sub-navigation sections, keyed by the section's link (COT links use the WTI path). */
export const sectionSources: Record<string, string[]> = {
  // Metals and equities routes embedded in Data Explorer and Administration.
  '/commodities/copper/fundamentals': ['usgs_metals', 'comtrade_metals'],
  '/commodities/gold/fundamentals': ['usgs_metals', 'comtrade_metals', 'treasury_gold'],
  '/commodities/silver/fundamentals': ['usgs_metals', 'comtrade_metals'],
  '/commodities/gold/bank-participation': ['cftc_bank_participation'],
  '/commodities/silver/bank-participation': ['cftc_bank_participation'],
  '/equities/instruments': ['equity_market'],
  '/equities/options': ['equity_options'],
  '/equities/etfs': ['equity_etfs'],
  '/equities/companies': ['equity_company_research'],
  '/equities/collection': ['equity_market', 'equity_options'],
  // Energy
  '/energy': ['asian_oil', 'eia_international', 'energy_institute', 'jodi', 'official_production'],
  '/energy/countries': [],
  '/energy/oil': ['asian_oil', 'eia_international', 'jodi'],
  '/energy/production': ['asian_oil', 'eia_international', 'eia_petroleum', 'jodi', 'official_production'],
  '/energy/supply': ['eia_international', 'jodi', 'official_production'],
  '/energy/consumption': ['asian_oil', 'eia_international', 'jodi', 'market_context'],
  '/energy/products': ['asian_oil', 'jodi'],
  '/energy/trade': ['asian_oil', 'census_trade', 'comtrade', 'comtrade_backfill', 'eia_petroleum', 'eurostat', 'jodi', 'petroleum_trade'],
  '/energy/refining': ['asian_oil', 'eia_weekly', 'jodi'],
  '/energy/inventories': ['anre', 'asian_oil', 'australia', 'desnz', 'eia_petroleum', 'eia_weekly', 'eurostat', 'jodi', 'statcan'],
  '/energy/shipping': ['gfw_shipping', 'portwatch', 'tanker_activity'],
  '/energy/aviation': ['aviation_activity', 'bts', 'jodi', 'market_context'],
  '/energy/drilling': ['baker_hughes', 'eia_petroleum'],
  '/energy/gas-lng': ['entsog', 'gie'],
  '/energy/gas-lng/us-monthly': ['eia_gas_monthly'],
  '/energy/weather': ['eia_gas_weekly', 'eia_weekly', 'gulf_disruptions', 'market_context', 'noaa_gfs', 'noaa_weather'],
  '/energy/gulf-supply-disruptions': ['gulf_disruptions'],
  '/energy/macro': ['energy_institute', 'us_macro', 'market_context', 'world_bank'],
  '/energy/long-term': ['energy_institute'],
  '/energy/prices': ['pricing'],
  '/energy/positioning': COT,
  '/energy/data-sources': [],
  // Options Flow
  '/options-flow/overview': ['options'],
  '/options-flow/volatility': ['ibkr_futures_history', 'options'],
  '/options-flow/trading': ['ibkr_futures_history', 'options'],
  '/options-flow/oi-volume': ['options'],
  '/options-flow/gamma': ['options'],
  '/options-flow/portfolio': ['options'],
  '/options-flow/sync': [],
  // EIA
  '/eia/global-balance': ['pricing', 'steo'],
  '/eia/overview': EIA_WEEKLY,
  '/eia/crude-stocks': EIA_WEEKLY,
  '/eia/supply-demand': ['eia_petroleum', 'eia_weekly'],
  '/eia/cushing': EIA_WEEKLY,
  '/eia/production': EIA_WEEKLY,
  '/eia/imports': EIA_WEEKLY,
  '/eia/refinery-inputs': EIA_WEEKLY,
  '/eia/gasoline': EIA_WEEKLY,
  '/eia/distillates': EIA_WEEKLY,
  '/eia/jet-fuel': EIA_WEEKLY,
  '/eia/spr': EIA_WEEKLY,
  '/eia/gas-storage': ['eia_gas_weekly'],
  '/eia/padd2': ['eia_petroleum', 'eia_weekly'],
  // COT
  '/cot': COT,
  '/cot/wti/positioning': COT,
  '/cot/wti/managed-money': COT,
  '/cot/wti/producers': COT,
  '/cot/wti/swap-dealers': COT,
  '/cot/wti/long-vs-short': COT,
  '/cot/wti/extremes': COT,
  '/cot/wti/open-interest': COT,
  // JODI
  '/jodi/overview': JODI,
  '/jodi/production': JODI,
  '/jodi/demand': JODI,
  '/jodi/exports': JODI,
  '/jodi/imports': JODI,
  '/jodi/product-trade': JODI,
  '/jodi/inventories': JODI,
  '/jodi/refinery-intake': JODI,
  '/jodi/country/US': JODI,
  '/jodi/balance': ['jodi', 'pricing'],
  // Rig Count, Markets and Model
  '/rigs/oil': ['baker_hughes'],
  '/rigs/gas': ['baker_hughes'],
  '/rigs/total': ['baker_hughes'],
  '/markets/wti': ['pricing'],
  '/markets/brent': ['pricing'],
  '/markets/spread': ['pricing'],
  '/markets/usd': ['us_macro'],
  '/markets/henry-hub': ['pricing'],
  '/model/zscores': MODEL,
  '/model/features': MODEL
}
