import { sectionSources, tabSources } from './changeSources.ts'

// Subject-led navigation. Areas hold sections; a section lists entries:
//  - a standalone page: an existing route kept at its own URL (large analytical pages, operations);
//  - a subject page (/desk/<area>/<subject>): existing pages and panels combined on one page, as blocks.
// A route block embeds existing routes unchanged (components/EmbeddedRoute.tsx); its tabs switch between parallel
// views of one template (EIA series, rigs, COT views...). A panel block mounts a panel that used to live on Market
// Pulse or Seasonality (components/subjectPanels.tsx). Each existing route belongs to exactly one primary block or
// standalone entry; its URL redirects there (?at= keeps the exact location).
// Embedded routes keep their own path as read-tracking page, so chart read state and change dots carry over.

export type Tab = { label: string; path: string; group?: string; sources?: string[] }
export type RouteBlock = {
  kind: 'route'; id: string; title: string; tabs: Tab[]
  /** Further paths that stay inside this block (`*` = one segment; a pattern also covers deeper paths). */
  scope?: string[]
  /** A second placement (Data Explorer): reachable here, but old URLs redirect to the primary placement. */
  secondary?: boolean
  /** The named group of the subject page this block belongs to (see `under`). */
  heading?: string
}
export type PanelId =
  | 'physical-confirmation' | 'global-balance' | 'international-inventories' | 'wti-structure' | 'weekly-price' | 'forward-curve'
  | 'wti-xop' | 'us-inventory-detail' | 'regional-product-inventories' | 'us-physical-flows' | 'wti-big-four'
  | 'positioning-model' | 'positioning-research' | 'inventory-hedger' | 'oil-rigs' | 'us-production' | 'country-production'
  | 'global-trade-flows' | 'hormuz' | 'inventory-build-draw' | 'price-readings'
export type PanelBlock = { kind: 'panel'; id: PanelId; title: string; sources: string[]; heading?: string }
export type Block = RouteBlock | PanelBlock

type EntryBase = { id: string; label: string; description: string; group?: string }
/** `why`: the reason this page is not combined into a subject page (listed in the before/after inventory). */
/** `sources`: config/data_sources.json ids for its change dot, when config/changeSources.ts does not map `to`. */
export type Standalone = EntryBase & { kind: 'page'; to: string; why: string; scope?: string[]; sources?: string[] }
export type Subject = EntryBase & { kind: 'subject'; blocks: Block[] }
export type Entry = Standalone | Subject
export type NavSection = { id: string; label: string; entries: Entry[] }
/**
 * `base`: the area's landing path; its subject pages are `<base>/<subject>`. Oil areas leave it out and live at
 * /desk/<area>. Areas of other commodities and asset classes set it (sections/: /commodities/natural-gas).
 */
export type NavArea = { id: string; label: string; summary: string; utility?: boolean; base?: string; sections: NavSection[] }

/** Market Pulse panels that the new navigation shows on subject pages instead (Market Pulse detailed chart links). */
export const PULSE_MOVED: PanelId[] = [
  'wti-structure', 'weekly-price', 'forward-curve', 'wti-xop', 'global-balance', 'international-inventories', 'us-inventory-detail',
  'regional-product-inventories', 'us-physical-flows', 'wti-big-four', 'positioning-model', 'positioning-research', 'inventory-hedger',
  'oil-rigs', 'us-production', 'country-production', 'global-trade-flows', 'physical-confirmation', 'hormuz'
]
/** Anchors of other pages whose panel moved to a subject page: /seasonality#inventory-build-draw. */
export const MOVED_ANCHORS: Record<string, PanelId[]> = { '/': PULSE_MOVED, '/seasonality': ['inventory-build-draw'] }
/** Pulse panels shown elsewhere as part of a whole page: the speculative positioning panel is on the COT overview. */
export const PULSE_ALIASES: Record<string, string> = { 'speculative-oil-positioning': '/cot#speculative-oil-positioning' }

const EIA = ['eia_weekly']
const JODI = ['jodi']
const t = (label: string, path: string, extra: Partial<Tab> = {}): Tab => ({ label, path, ...extra })
const route = (id: string, title: string, tabs: Tab[], extra: Partial<RouteBlock> = {}): RouteBlock => ({ kind: 'route', id, title, tabs, ...extra })
const panel = (id: PanelId, title: string, sources: string[]): PanelBlock => ({ kind: 'panel', id, title, sources })
const page = (id: string, label: string, to: string, description: string, why: string, extra: Partial<Standalone> = {}): Standalone => ({
  kind: 'page',
  id,
  label,
  to,
  description,
  why,
  ...extra
})
/** Blocks shown under one heading on their subject page (and grouped in its on-page index). */
const under = (heading: string, blocks: Block[]): Block[] => blocks.map((block) => ({ ...block, heading }))
const subject = (id: string, label: string, description: string, blocks: Block[]): Subject => ({ kind: 'subject', id, label, description, blocks })
/** The builders, for navigation defined by other sections (sections/<section>/). */
export { t as tab, route, panel, page, under, subject }

const ENERGY_SECTIONS: Array<[string, string]> = [
  ['Overview', '/energy'], ['Countries', '/energy/countries'], ['Oil', '/energy/oil'], ['Production', '/energy/production'],
  ['Supply', '/energy/supply'], ['Demand', '/energy/consumption'], ['Products', '/energy/products'], ['Trade', '/energy/trade'],
  ['Refining', '/energy/refining'], ['Inventories', '/energy/inventories'], ['Shipping', '/energy/shipping'], ['Aviation', '/energy/aviation'],
  ['Drilling', '/energy/drilling'], ['Gas & LNG', '/energy/gas-lng'], ['U.S. monthly gas', '/energy/gas-lng/us-monthly'], ['Weather', '/energy/weather'],
  ['Gulf Supply Disruptions', '/energy/gulf-supply-disruptions'], ['Macro', '/energy/macro'], ['Long-term', '/energy/long-term'],
  ['Prices', '/energy/prices'], ['Positioning', '/energy/positioning'], ['Data Sources', '/energy/data-sources']
]
const EIA_SERIES: Array<[string, string]> = [
  ['Overview', '/eia/overview'], ['Crude stocks', '/eia/crude-stocks'], ['Cushing', '/eia/cushing'], ['SPR', '/eia/spr'],
  ['PADD 2', '/eia/padd2'], ['PADD 3', '/eia/padd3'], ['Gasoline stocks', '/eia/gasoline'], ['Distillate stocks', '/eia/distillates'],
  ['Production', '/eia/production'], ['Imports', '/eia/imports'], ['Exports', '/eia/exports'], ['Refinery inputs', '/eia/refinery-inputs'],
  ['Refinery utilization', '/eia/refinery-utilization'], ['Gasoline supplied', '/eia/gasoline-demand'],
  ['Distillate supplied', '/eia/distillate-demand'], ['Jet fuel supplied', '/eia/jet-fuel'], ['Flows vs stock change', '/eia/supply-demand'],
  ['STEO balance & forecasts', '/eia/global-balance']
]
const JODI_VIEWS: Array<[string, string]> = [
  ['Global', '/jodi/overview'], ['Production', '/jodi/production'], ['Demand', '/jodi/demand'], ['Exports', '/jodi/exports'],
  ['Imports', '/jodi/imports'], ['Product trade', '/jodi/product-trade'], ['Inventories', '/jodi/inventories'],
  ['Refinery intake', '/jodi/refinery-intake'], ['Country', '/jodi/country/US'], ['Balance', '/jodi/balance']
]
const COT_VIEWS: Array<[string, string]> = [
  ['Net positioning', 'positioning'], ['Managed money', 'managed-money'], ['Producers', 'producers'], ['Swap dealers', 'swap-dealers'],
  ['Long vs short', 'long-vs-short'], ['Extremes', 'extremes'], ['Open interest', 'open-interest']
]
const eiaTab = (label: string, slug: string) => t(label, `/eia/${slug}`, { group: 'eia', sources: EIA })
const jodiTab = (label: string, view: string) => t(label, `/jodi/${view}`, { group: 'jodi', sources: JODI })

export const navigation: NavArea[] = [
  {
    id: 'overview', label: 'Overview', summary: 'What is moving the oil market, what changed since you last looked, and the prepared assessment.',
    sections: [{
      id: 'overview', label: 'Overview', entries: [
        page('market-pulse', 'Market Pulse', '/', 'Factor overview, candidate signals, ranked changes, catalysts and releases, bull vs bear evidence, readings and trading implications.',
          'The home page: a summary across every subject that links to the detailed charts on their subject pages.'),
        page('what-changed', 'What changed', '/what-changed', 'Ranked change feed by tier and category, source freshness and key-series sparklines.',
          'A cross-subject feed of changes since each source\'s last release; it belongs to no single subject.'),
        subject('assessment', 'Assessment & physical confirmation', 'Prepared evidence assessment by dimension with per-evidence history, and whether physical data confirm price: price, M1−M2, STEO implied balance and JODI stock change.', [
          panel('physical-confirmation', 'Physical market confirmation', ['pricing', 'steo', 'jodi']),
          route('oil-market', 'Oil market assessment', [t('Assessment', '/oil-market')], { scope: ['/oil-market'] })
        ])
      ]
    }]
  },
  {
    id: 'fundamentals', label: 'Fundamentals', summary: 'Reported supply, demand, balances and inventories, whichever agency publishes them.',
    sections: [
      {
        id: 'balance', label: 'Balance, supply & demand', entries: [
          subject('global-balance', 'Global balance', 'STEO supply/demand and implied balance with vintages, the point-in-time balance monitor (regions, attribution, OPEC+, source agreement), JODI balance and global series, and global energy statistics.', [
            ...under('Current balance', [
              panel('global-balance', 'Global oil supply/demand balance', ['steo']),
              route('supply-demand', 'Supply & demand monitor', [t('Monitor', '/supply-demand')])
            ]),
            ...under('Forecasts & vintages', [route('steo', 'STEO balance & forecasts', [t('STEO', '/eia/global-balance', { group: 'eia' })])]),
            ...under('Reported statistics', [
              route('jodi-global', 'JODI global', [jodiTab('Physical balance', 'balance'), jodiTab('Global overview', 'overview')]),
              route('energy-global', 'Global energy statistics', [t('Overview', '/energy'), t('Oil', '/energy/oil')])
            ])
          ]),
          subject('production', 'Production, OPEC+ & drilling', 'US weekly and monthly production, country production across sources, OPEC and OPEC+ production, forecasts and targets, and oil, gas and total rigs.', [
            ...under('United States', [
              panel('us-production', 'US production & growth', ['eia_weekly', 'eia_petroleum']),
              route('eia-production', 'US weekly production (EIA)', [eiaTab('Weekly production', 'production')]),
              panel('oil-rigs', 'US oil-directed rig count', ['baker_hughes', 'pricing']),
              route(
                'rigs',
                'Rig counts',
                [
                  t(
                    'Oil',
                    '/rigs/oil',
                    { group: 'rigs' }
                  ),
                  t(
                    'Gas',
                    '/rigs/gas',
                    { group: 'rigs' }
                  ),
                  t(
                    'Total',
                    '/rigs/total',
                    { group: 'rigs' }
                  )
                ],
                { scope: ['/rigs'] }
              ),
              route('drilling', 'Drilling & productivity', [t('Drilling', '/energy/drilling')])
            ]),
            ...under('Countries & OPEC+', [
              panel('country-production', 'Country production growth', ['official_production', 'jodi', 'eia_international']),
              route('opec', 'OPEC & OPEC+', [t('OPEC', '/opec')]),
              route('energy-production', 'Production by country', [t('Production', '/energy/production'), t('Supply', '/energy/supply')]),
              route('jodi-production', 'JODI production', [jodiTab('Production', 'production')])
            ])
          ]),
          subject('demand', 'Demand, refining & products', 'Consumption across sources, US product supplied, aviation activity, US refinery inputs and utilization, refinery intake by country, and refining and product statistics.', [
            ...under('United States · weekly', [
              route(
                'us-supplied',
                'US product supplied (EIA)',
                [
                  eiaTab(
                    'Gasoline',
                    'gasoline-demand'
                  ),
                  eiaTab(
                    'Distillate',
                    'distillate-demand'
                  ),
                  eiaTab(
                    'Jet fuel',
                    'jet-fuel'
                  )
                ]
              ),
              route('eia-refinery', 'US refinery operations (EIA)', [eiaTab('Crude inputs', 'refinery-inputs'), eiaTab('Utilization', 'refinery-utilization')])
            ]),
            ...under('Global demand', [
              route('energy-consumption', 'Consumption by country', [t('Consumption', '/energy/consumption')]),
              route('jodi-demand', 'JODI demand', [jodiTab('Demand', 'demand')]),
              route('aviation', 'Aviation activity', [t('Aviation', '/energy/aviation')])
            ]),
            ...under('Refining & products', [
              route('jodi-refinery', 'JODI refinery intake', [jodiTab('Refinery intake', 'refinery-intake')]),
              route('energy-refining', 'Refining & product statistics', [t('Refining', '/energy/refining'), t('Products', '/energy/products')])
            ])
          ])
        ]
      },
      {
        id: 'inventories', label: 'Inventories', entries: [
          page('inventory-intel', 'Inventory intelligence', '/inventories', 'Are inventories tightening? API vs EIA, crude, products, SPR, OECD/global, regional and EU stocks, WPSR surprises.',
            'The inventory overview across US, regional and global stocks; the US and global subject pages hold the source detail it links to.'),
          subject('us-inventories', 'US inventories', 'EIA weekly stocks by scope, seasonal detail, Cushing/SPR/refinery flows, flows vs stock change and build/draw seasonality.', [
            route('eia-stocks', 'US weekly stocks (EIA)', [
              eiaTab('Report overview', 'overview'), eiaTab('Crude', 'crude-stocks'), eiaTab('Cushing', 'cushing'), eiaTab('SPR', 'spr'),
              eiaTab('PADD 2', 'padd2'), eiaTab('PADD 3', 'padd3'), eiaTab('Gasoline', 'gasoline'), eiaTab('Distillates', 'distillates')
            ]),
            panel('us-inventory-detail', 'US petroleum inventory detail', ['eia_weekly']),
            panel('us-physical-flows', 'US physical flows & SPR', ['eia_weekly', 'ibkr_futures_history', 'pricing']),
            route('eia-flows', 'Crude flows vs stock change', [eiaTab('Flows vs stock change', 'supply-demand')]),
            panel('inventory-build-draw', 'Inventory build/draw seasonality', ['eia_weekly', 'eia_petroleum', 'eurostat', 'jodi'])
          ]),
          subject('global-inventories', 'Global & regional inventories', 'JODI fixed-country basket and China crude balance, regional product stocks, country stocks and China product stocks.', [
            panel('international-inventories', 'International oil inventories', ['jodi', 'gacc', 'asian_oil']),
            panel('regional-product-inventories', 'Regional product inventories', ['eia_weekly', 'eurostat', 'asian_oil']),
            route('energy-inventories', 'Regional & country stocks', [t('Inventories', '/energy/inventories')]),
            route('jodi-inventories', 'JODI inventories', [jodiTab('Inventories', 'inventories')]),
            route('china-products', 'China product stocks', [t('China products', '/china-products')])
          ])
        ]
      },
      {
        id: 'regional', label: 'Countries & related energy', entries: [
          subject('countries', 'Country profiles', 'Country directory, comparison and per-country subject pages, and every JODI series for one country.', [
            route('energy-countries', 'Country profiles', [t('Countries', '/energy/countries')], { scope: ['/energy/countries'] }),
            route('jodi-country', 'JODI country explorer', [t('Country', '/jodi/country/US', { group: 'jodi', sources: JODI })], { scope: ['/jodi/country'] })
          ]),
          subject('gas-long-term', 'Gas, LNG & long-term energy', 'Gas storage, LNG facilities and pipeline flows; annual long-term energy mix.', [
            route('gas', 'Gas & LNG', [t('Gas & LNG', '/energy/gas-lng')], { scope: ['/energy/gas-lng'] }),
            route('long-term', 'Long-term energy', [t('Long-term', '/energy/long-term')])
          ])
        ]
      }
    ]
  },
  {
    id: 'physical', label: 'Physical Markets', summary: 'Trade flows, shipping, disruptions and weather: evidence of oil moving or not moving.',
    sections: [{
      id: 'physical', label: 'Physical markets', entries: [
        subject('trade', 'Trade flows', 'Global and bilateral trade, US imports and exports, JODI crude and product trade, and China trade.', [
          panel('global-trade-flows', 'Global oil trade flows', ['jodi', 'comtrade', 'eurostat', 'census_trade', 'petroleum_trade']),
          route('us-trade', 'US crude imports & exports (EIA)', [eiaTab('Imports', 'imports'), eiaTab('Exports', 'exports')]),
          route(
            'jodi-trade',
            'JODI trade',
            [
              jodiTab(
                'Crude imports',
                'imports'
              ),
              jodiTab(
                'Crude exports',
                'exports'
              ),
              jodiTab(
                'Product trade',
                'product-trade'
              )
            ]
          ),
          route('china-trade', 'China trade', [t('China trade', '/china-trade')]),
          // Last: the bilateral explorer is the heaviest block of the dashboard and mounts only when scrolled to.
          route('energy-trade', 'Customs, bilateral & petroleum trade', [t('Trade', '/energy/trade')])
        ]),
        subject('shipping', 'Shipping & chokepoints', 'Hormuz and Gulf flows, ports and chokepoints, regional tanker activity and the experimental AIS pilot.', [
          panel('hormuz', 'Hormuz supply disruption summary', ['portwatch', 'nga', 'official_notices']),
          route('gulf-flows', 'Hormuz & Gulf oil flows', [t('Gulf flows', '/gulf-flows')]),
          route('ports', 'Ports & chokepoints', [t('Ports & chokepoints', '/energy/shipping')], { scope: ['/energy/shipping'] }),
          route('ais', 'Experimental AIS', [t('Experimental AIS', '/tanker-activity')])
        ]),
        subject('disruptions', 'Disruptions & weather', 'Official notices, NGA warnings, satellite evidence, physical observations, storms and weather.', [
          route('physical', 'Disruptions & evidence', [t('Disruptions', '/physical')]),
          route('observations', 'Physical observations', [t('Observations', '/market-intelligence/physical')]),
          route('weather', 'Weather & storms', [t('Weather', '/energy/weather'), t('Gulf of Mexico storms', '/energy/gulf-supply-disruptions')])
        ])
      ]
    }]
  },
  {
    id: 'financial', label: 'Financial Markets', summary: 'Prices, curves and spreads, positioning, options and macro context.',
    sections: [{
      id: 'markets', label: 'Markets', entries: [
        subject('prices', 'Prices', 'Latest readings, WTI spot vs futures structure, this week\'s prices, spot histories, key spreads, the diesel crack and listed curves.', [
          panel('price-readings', 'Latest prices', ['pricing']),
          panel('wti-structure', 'WTI price vs futures structure', ['pricing', 'ibkr_futures_history']),
          panel('weekly-price', 'Oil price this week', ['ibkr_futures_intraday']),
          route(
            'spot',
            'Spot prices',
            [
              t(
                'WTI',
                '/markets/wti',
                { group: 'fred' }
              ),
              t(
                'Brent',
                '/markets/brent',
                { group: 'fred' }
              ),
              t(
                'Brent–WTI',
                '/markets/spread',
                { group: 'fred' }
              )
            ]
          ),
          route('pricing', 'Pricing, spreads & cracks', [t('Pricing', '/pricing')]),
          route('energy-prices', 'Price series explorer', [t('Prices', '/energy/prices')])
        ]),
        subject('curves', 'Curves & market structure', 'Is the curve confirming fundamentals? Curve shape, WTI vs Brent, spread history, confirmation matrix and the WTI forward curve.', [
          route('market-structure', 'Market structure', [t('Market structure', '/market-structure')]),
          panel('forward-curve', 'WTI futures curve & curve change', ['ibkr_futures_history'])
        ]),
        subject('positioning', 'Positioning (COT)', 'Instrument cards, the speculative basket, and per-instrument participant views with report selection.', [
          route('cot-overview', 'COT overview & speculative basket', [t('Overview', '/cot', { group: 'cot' })]),
          route('cot-views', 'By instrument', COT_VIEWS.map(([label, view]) => t(label, `/cot/wti/${view}`, { group: 'cot' })), { scope: ['/cot/*/*'] }),
          route('energy-positioning', 'Positioning series explorer', [t('Positioning', '/energy/positioning')])
        ]),
        subject('options', 'Options', 'Chain overview, volatility, open interest and volume, and gamma, with shared expiry and comparison filters.', [
          route('options', 'CL options', [
            t('Overview', '/options-flow/overview'), t('Volatility', '/options-flow/volatility'), t('Trading', '/options-flow/trading'),
            t('OI & volume', '/options-flow/oi-volume'), t('Gamma', '/options-flow/gamma')
          ], { scope: ['/options-flow'] })
        ]),
        subject('macro', 'Macro & relative markets', 'The dollar, macro and structural indicators, and WTI vs oil equities.', [
          route('usd', 'U.S. dollar', [t('U.S. dollar', '/markets/usd', { group: 'fred' })]),
          panel('wti-xop', 'WTI vs oil equities (XOP)', ['ibkr_equities', 'ibkr_futures_history']),
          route('energy-macro', 'Macro & structural', [t('Macro', '/energy/macro')])
        ])
      ]
    }]
  },
  {
    id: 'intelligence', label: 'Market Intelligence', summary: 'Catalysts, released data vs consensus, market drivers, prediction markets and scenarios.',
    sections: [{
      id: 'intelligence', label: 'Market intelligence', entries: [
        subject('events', 'Events & catalysts', 'Oil market calendar with per-event detail, and released data vs consensus.', [
          route('catalysts', 'Catalyst tracker', [t('Catalysts', '/catalysts')], { scope: ['/catalysts'] }),
          route('releases', 'Releases & consensus', [t('Releases', '/events')])
        ]),
        subject('drivers', 'Drivers, prediction markets & scenarios', 'Driver monitor and review queue, Polymarket watchlist and the scenario monitor.', [
          route('market-intelligence', 'Market intelligence', [
            t('Drivers', '/market-intelligence/drivers'), t('Prediction markets', '/market-intelligence/polymarket'),
            t('Scenarios', '/market-intelligence/scenarios')
          ], { scope: ['/market-intelligence'] })
        ])
      ]
    }]
  },
  {
    id: 'research', label: 'Research', summary: 'Studies and descriptive statistics. Several are null results, labelled as such on their pages.',
    sections: [{
      id: 'research', label: 'Research', entries: [
        subject('price-studies', 'Price, seasonal & event studies', 'WTI seasonal path, monthly statistics and return heatmap, WTI spot price vs. selected U.S. petroleum stocks, and price reactions to data releases.', [
          route('seasonality', 'WTI seasonality', [t('Seasonality', '/seasonality')]),
          panel('wti-big-four', 'WTI spot price vs. selected U.S. petroleum stocks', ['eia_weekly', 'pricing']),
          route('event-studies', 'Release reaction studies', [t('Event studies', '/event-studies')])
        ]),
        subject('positioning-studies', 'Positioning & hedger studies', 'Managed money momentum model, COT predictability and inventory hedger behaviour.', [
          panel('positioning-model', 'Managed money momentum model', ['cftc_cot', 'pricing']),
          panel('positioning-research', 'COT positioning predictability', ['cftc_cot', 'pricing']),
          panel('inventory-hedger', 'Inventory hedger behaviour', ['cftc_cot', 'eia_weekly', 'pricing'])
        ]),
        subject('signal-research', 'Signals & features', 'Candidate signal research and the standardized feature explorer.', [
          route('signal-research', 'Candidate signal research', [t('Signal research', '/signals/research')]),
          route(
            'model',
            'Features',
            [
              t(
                'Z-scores',
                '/model/zscores',
                { group: 'model' }
              ),
              t(
                'Feature explorer',
                '/model/features',
                { group: 'model' }
              )
            ],
            { scope: ['/model'] }
          )
        ])
      ]
    }]
  },
  {
    id: 'trading', label: 'Trading & Risk', summary: 'Live signals, options positions and portfolio risk.',
    sections: [{
      id: 'trading', label: 'Trading & risk', entries: [
        page('signals', 'Signal monitor', '/signals', 'Live rule states, transitions and supporting/contradicting evidence.',
          'A live monitoring page checked on its own; candidate signal research is under Research.'),
        subject('risk', 'Portfolio & risk', 'Greeks, revaluation scenarios, P/L ladder, positioning and options context, and the options position editor.', [
          route('risk', 'Positioning & portfolio risk', [t('Risk', '/risk')]),
          route('portfolio', 'Options portfolio', [t('Portfolio', '/options-flow/portfolio')])
        ])
      ]
    }]
  },
  {
    id: 'explorer',
    label: 'Data Explorer',
    utility: true,
    summary: 'Every source-native view with its full controls, grouped by publisher. Subject pages show the same views in context.',
    sections: [{
      id: 'sources', label: 'By source', entries: [
        subject('sources', 'Explore by source', 'Energy catalog sections, every EIA weekly series, every JODI view, publisher market series and the chart builder.', [
          route('explore-energy', 'Energy catalog', ENERGY_SECTIONS.map(([label, path]) => t(label, path)), { scope: ['/energy'], secondary: true }),
          route(
            'explore-eia',
            'EIA',
            EIA_SERIES.map(([label, path]) => t(
              label,
              path,
              {
                group: 'eia',
                sources: sectionSources[path] ?? EIA
              }
            )),
            {
              scope: ['/eia'],
              secondary: true
            }
          ),
          route(
            'explore-jodi',
            'JODI',
            JODI_VIEWS.map(([label, path]) => t(
              label,
              path,
              {
                group: 'jodi',
                sources: sectionSources[path] ?? JODI
              }
            )),
            {
              scope: ['/jodi'],
              secondary: true
            }
          ),
          route('explore-markets', 'Publisher market series', [
            t('WTI', '/markets/wti', { group: 'fred' }), t('Brent', '/markets/brent', { group: 'fred' }),
            t('Brent–WTI', '/markets/spread', { group: 'fred' }), t('U.S. dollar', '/markets/usd', { group: 'fred' })
          ], { scope: ['/markets'], secondary: true }),
          route('explore-metals', 'Metals fundamentals', [
            t('Copper', '/commodities/copper/fundamentals'),
            t('Gold', '/commodities/gold/fundamentals'),
            t('Silver', '/commodities/silver/fundamentals')
          ], { secondary: true }),
          route('explore-bank-participation', 'CFTC Bank Participation Reports', [
            t('Gold', '/commodities/gold/bank-participation', { sources: sectionSources['/commodities/gold/bank-participation'] }),
            t('Silver', '/commodities/silver/bank-participation', { sources: sectionSources['/commodities/silver/bank-participation'] })
          ], { secondary: true }),
          route('explore-equities', 'Listed equity prices', [t('Equities', '/equities/instruments')], { secondary: true }),
          route('explore-equity-options', 'Listed equity options', [t('Equity options', '/equities/options')], { secondary: true }),
          route('explore-equity-etfs', 'SEC fund portfolios and flows', [
            t('ETFs', '/equities/etfs')
          ], { secondary: true }),
          route('explore-equity-company', 'Equity company research', [
            t('Companies', '/equities/companies')
          ], { secondary: true }),
          route('charts', 'Chart builder & gallery', [t('Chart builder', '/charts'), t('Chart gallery', '/charts/gallery')], { scope: ['/charts'] })
        ])
      ]
    }]
  },
  {
    id: 'quantlab', label: 'QuantLab', utility: true, summary: 'How signals, features and events related to later prices, with baselines and uncertainty.',
    sections: [{
      id: 'research', label: 'Research', entries: [
        page('quantlab', 'Overview', '/quantlab', 'Research tools, and conditional, release, cross-market, strategy and analog studies.',
          'Studies share one form and their saved runs.', { sources: [] }),
        page('quantlab-signals', 'Signal Research', '/quantlab/signals', 'What followed a signal or feature value across instruments, timeframes and forward horizons.',
          'A configuration, its background job and results share one page and one link.', { sources: [] }),
        page('quantlab-strategies', 'Strategies', '/quantlab/strategies', 'Trading rules built from research signals, with sizing, risk limits and a backtest on stored prices.',
          'The rules, their saved versions and a test result share one page.', { sources: [] }),
        page('quantlab-backtests', 'Backtests', '/quantlab/backtests', 'Completed strategy tests, and strategies side by side across instruments and timeframes.',
          'Compares runs of many strategies and markets.', { sources: [] }),
        page('quantlab-library', 'Signal Library', '/quantlab/library', 'Every registered signal and forward outcome, with parameters and data requirements.',
          'The catalog belongs to no single market.', { sources: [] }),
        page('quantlab-saved', 'Saved Research', '/quantlab/saved', 'Saved configurations to rename, duplicate, rerun and compare.',
          'Private configurations of this installation.', { sources: [] })
      ]
    }]
  },
  {
    id: 'admin', label: 'Administration', utility: true, summary: 'Source health, collection status and recovery actions.',
    sections: [{
      id: 'settings', label: 'Settings', entries: [
        page('plugins', 'Plugins', '/settings/plugins', 'Install and manage research plugins.', 'Installation settings.'),
        page('appearance', 'Appearance', '/settings/appearance', 'Choose the dashboard theme.', 'The theme applies across the dashboard.'),
        page('provider-settings', 'Data Sources', '/settings/data-sources', 'Provider collection switches and licensing information.',
          'Existing observations remain available when collection is paused.'),
        page('application-settings', 'Application', '/settings/application', 'Credentials, broker connections and collection options.',
          'Saved values take priority over the environment.'),
        page('ai-settings', 'AI Research', '/settings/ai', 'Model providers, data disclosure, limits and MCP access.',
          'Chat and the MCP server share one set of read-only tools.'),
        page('storage', 'Storage & Recovery', '/storage', 'Storage locations, backups, restore and moving to another computer.',
          'Filesystem and backup status is useful independently of collector status.'),
        page('volatility-collection', 'Volatility collection', '/settings/volatility-collection', 'Manage the daily volatility collection watchlist.',
          'Review per-instrument freshness, expected sessions and provider failures.')
      ]
    }, {
      id: 'operations', label: 'Data operations', entries: [
        subject('collection', 'Sources & collection', 'Scheduler status, IBKR collection, source health, freshness and recent runs; Energy dataset health; options collection slots, attempts and coverage.', [
          route('data-sources', 'Sources & quality', [t('Sources', '/data-sources')]),
          route('energy-data-sources', 'Energy dataset health', [t('Energy datasets', '/energy/data-sources')]),
          route('equities-collection', 'Equities collection', [t('Equity collection', '/equities/collection')]),
          route('options-sync', 'Options collection', [t('Options data & sync', '/options-flow/sync')])
        ]),
        page('data-recovery', 'Recovery', '/data-recovery', 'Manual recovery tasks, uploads and logs.',
          'Runs state-changing recovery actions; kept apart from read-only pages.')
      ]
    }]
  }
]

// ----------------------------------------------------------------------------- lookups

/** Path segments of a normalized path. */
function segments(path: string) {
  return path.replace(/\/+$/, '').split('/').filter(Boolean)
}

/** How well `pattern` matches `path`: 0 = no match; exact matches outrank prefixes; longer prefixes outrank shorter. */
export function matchScore(pattern: string, path: string, prefix = true) {
  const want = segments(pattern)
  const have = segments(path)
  if (want.length > have.length) return 0
  if (want.length === 0) return have.length === 0 ? 1000 : 0
  for (let i = 0; i < want.length; i += 1) if (want[i] !== '*' && want[i] !== have[i]) return 0
  if (want.length === have.length) return 1000 + want.length
  return prefix ? want.length : 0
}

export type Placement = { area: NavArea; section: NavSection; entry: Entry; block?: RouteBlock }

// The lookups take the areas to search; the default is the Oil areas above. The application shell passes every
// registered area (sections/registry.ts: allAreas).

export function entries(areas: NavArea[] = navigation): Array<{ area: NavArea; section: NavSection; entry: Entry }> {
  return areas.flatMap((area) => area.sections.flatMap((section) => section.entries.map((entry) => ({ area, section, entry }))))
}

/** An area's landing path: /desk/<area> for Oil, its `base` elsewhere. */
export function areaBase(area: NavArea) {
  return area.base ?? `/desk/${area.id}`
}

export function subjectPath(area: NavArea, entry: Entry) {
  return `${areaBase(area)}/${entry.id}`
}

/** The link of an entry: a standalone page's own route, or the subject page. */
export function entryLink(area: NavArea, entry: Entry) {
  return entry.kind === 'page' ? entry.to : subjectPath(area, entry)
}

/** How well a block holds `path`: its tab paths exactly, its scope patterns also deeper. */
export function blockScore(block: RouteBlock, path: string) {
  return Math.max(0, ...block.tabs.map((tab) => matchScore(tab.path, path, false)), ...(block.scope ?? []).map((pattern) => matchScore(pattern, path)))
}

function standaloneScore(entry: Standalone, path: string) {
  return Math.max(matchScore(entry.to, path, false), ...(entry.scope ?? []).map((pattern) => matchScore(pattern, path)))
}

/**
 * Where an existing route lives: its standalone entry or primary block (secondary placements when nothing else holds
 * it). Ties go to the earlier entry. Subject page paths resolve to their subject.
 */
export function resolvePlacement(pathname: string, secondary = true, areas: NavArea[] = navigation): Placement | null {
  let best: Placement | null = null
  let bestScore = 0
  for (const { area, section, entry } of entries(areas)) {
    if (entry.kind === 'subject' && matchScore(subjectPath(area, entry), pathname, false)) return { area, section, entry }
    if (entry.kind === 'page') {
      const score = standaloneScore(entry, pathname)
      if (score > bestScore) {
        best = { area, section, entry }
        bestScore = score
      }
      continue
    }
    for (const block of entry.blocks) {
      if (block.kind !== 'route') continue
      // Secondary placements count only below any primary match.
      const score = blockScore(block, pathname) / (block.secondary ? 10_000 : 1)
      if ((secondary || !block.secondary) && score > bestScore) {
        best = { area, section, entry, block }
        bestScore = score
      }
    }
  }
  return best
}

/** Where a moved Market Pulse panel now lives. */
export function panelPlacement(id: PanelId, areas: NavArea[] = navigation): { area: NavArea; entry: Subject; block: PanelBlock } | null {
  for (const { area, entry } of entries(areas)) {
    if (entry.kind !== 'subject') continue
    const block = entry.blocks.find((item): item is PanelBlock => item.kind === 'panel' && item.id === id)
    if (block) return { area, entry, block }
  }
  return null
}

/**
 * With the new navigation on: the subject page an existing URL opens on, or null to show the route itself (standalone
 * pages, the subject pages, and paths no primary block holds). `at` carries the full location into the block.
 */
/**
 * The area whose own page `pathname` is, for areas with a `base`: its landing (`base`) or a subject page
 * (`base/<subject>`). Other paths under a base are ordinary routes, placed like any other.
 */
export function baseAreaPage(pathname: string, areas: NavArea[] = navigation): NavArea | null {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname
  return areas.find((area) => area.base && (path === area.base || area.sections.some((section) => section.entries.some((entry) =>
    entry.kind === 'subject' && path === `${area.base}/${entry.id}`)))) ?? null
}

export function redirectFor(pathname: string, search = '', hash = '', areas: NavArea[] = navigation): string | null {
  const key = pathname.length > 1 ? pathname.replace(/\/+$/, '') : '/'
  const anchor = hash.replace(/^#/, '')
  // Previously copied chart links put the configuration on Data Explorer's outer URL.
  if (key === '/desk/explorer/sources') {
    const params = new URLSearchParams(search)
    const config = params.get('c')
    if (config && !params.has('at')) return redirectFor('/charts', `?${new URLSearchParams({ c: config })}`, '', areas)
  }
  if (key === '/' && PULSE_ALIASES[anchor]) {
    const [path, , panelHash] = splitLocation(PULSE_ALIASES[anchor])
    return redirectFor(path, search, panelHash, areas) ?? `${path}${search}${panelHash}`
  }
  // A moved panel's anchor opens the panel; otherwise the page itself resolves like any other route.
  const moved = MOVED_ANCHORS[key]?.includes(anchor as PanelId) ? panelPlacement(anchor as PanelId, areas) : null
  if (moved) return `${subjectPath(moved.area, moved.entry)}#${moved.block.id}`
  // Area landings and subject pages are already where they belong.
  if (pathname.startsWith('/desk') || baseAreaPage(pathname, areas)) return null
  const placement = resolvePlacement(pathname, false, areas)
  if (!placement?.block) return null
  const at = `${pathname}${search}${hash}`
  return `${subjectPath(placement.area, placement.entry)}?at=${encodeURIComponent(at)}#${placement.block.id}`
}

export function splitLocation(location: string): [string, string, string] {
  const hashAt = location.indexOf('#')
  const hash = hashAt >= 0 ? location.slice(hashAt) : ''
  const rest = hashAt >= 0 ? location.slice(0, hashAt) : location
  const queryAt = rest.indexOf('?')
  return queryAt >= 0 ? [rest.slice(0, queryAt), rest.slice(queryAt), hash] : [rest, '', hash]
}

// ----------------------------------------------------------------------------- change dots, visibility, search

const EIA_PREFIX = '/eia/'
/** Source ids behind a route, for change dots: its classic tab or section, else the template family's source. */
export function routeSources(path: string, declared?: string[]) {
  if (declared) return declared
  const key = path.length > 1 ? path.replace(/\/+$/, '') : path
  return tabSources[key] ?? sectionSources[key] ?? (key.startsWith(EIA_PREFIX) ? EIA : [])
}

export type ChangeLeaf = { page: string; sources: string[] }

/** The pages behind an entry: a standalone page, each embedded route, and the subject page for its panels. */
export function entryPages(area: NavArea, entry: Entry, instrument = 'wti'): ChangeLeaf[] {
  if (entry.kind === 'page') return [{ page: entry.to, sources: routeSources(entry.to, entry.sources) }]
  const leaves: ChangeLeaf[] = []
  const panelSources = new Set<string>()
  for (const block of entry.blocks) {
    if (block.kind === 'panel') {
      for (const id of block.sources) panelSources.add(id)
      continue
    }
    for (const tab of block.tabs) leaves.push({ page: tabLink(tab, instrument), sources: routeSources(tab.path, tab.sources) })
  }
  if (panelSources.size) leaves.push({ page: subjectPath(area, entry), sources: [...panelSources].sort() })
  return leaves
}

/** COT tabs follow the instrument in view (they are listed with the WTI path). */
export function tabLink(tab: Tab, instrument: string) {
  return tab.path.startsWith('/cot/wti/') ? tab.path.replace('/cot/wti/', `/cot/${instrument}/`) : tab.path
}

export type Catalog = { groups: Record<string, string[]> } | null
function groupVisible(group: string | undefined, catalog: Catalog) {
  return !group || !catalog || (catalog.groups[group]?.length ?? 0) > 0
}
export function tabVisible(tab: Tab, catalog: Catalog) {
  return groupVisible(tab.group, catalog)
}
/** An entry shows while its catalog group (if any) and, for a subject, any of its blocks has something to show. */
export function entryVisible(entry: Entry, catalog: Catalog) {
  if (!groupVisible(entry.group, catalog)) return false
  return entry.kind === 'page' || entry.blocks.some((block) => block.kind === 'panel' || block.tabs.some((tab) => tabVisible(tab, catalog)))
}

export function areaById(id: string | undefined) {
  return navigation.find((area) => area.id === id) ?? null
}

/** Case-insensitive search over entry and block names, descriptions, tabs, section and area; every term must match. */
export function searchEntries(query: string, areas: NavArea[] = navigation) {
  const terms = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!terms.length) return []
  return entries(areas).filter(({ area, section, entry }) => {
    const blocks = entry.kind === 'subject' ? entry.blocks.map((block) => `${block.title} ${block.kind === 'route' ? block.tabs.map((tab) => `${tab.label} ${tab.path}`).join(' ') : ''}`).join(' ') : entry.to
    const text = `${entry.label} ${entry.description} ${section.label} ${area.label} ${blocks}`.toLowerCase()
    return terms.every((term) => text.includes(term))
  })
}
