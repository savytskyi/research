# Navigation redesign: before/after inventory

Generated from `frontend/src/config/legacyNavigation.ts` (before) and `frontend/src/config/navigation.ts` (after) by `frontend/scripts/navInventory.ts`; `tests/navigation.test.ts` fails when this file is out of date. The classic menu inventory is retained for route coverage.

## Summary

| | Before (classic) | After (new navigation) |
|---|---|---|
| Top level | 32 report tabs in one row | 7 subject areas + 3 utility areas (Data Explorer, QuantLab, Administration) |
| Pages in the menu | 97 distinct tab and section links | 26 entries in the subject areas: 22 subject pages and 4 standalone pages |
| Market Pulse | Every detailed panel on one page | Summary with readings, evidence and links; detailed panels on their subject pages |
| Existing URLs | — | All still work. With the new navigation on they redirect to the subject page holding them; `?at=` keeps the exact path, query and fragment |

Each subject page stacks existing pages unchanged (each in its own router at its original path) and panels moved from Market Pulse or Seasonality, with an on-page index. No chart was reimplemented and none was dropped.

## Before → after, by classic tab

Every link of the classic header (report tab row and section rows) and where it lives now. "→" is where the old URL redirects.

| Classic tab | Classic link | New home | Old URL with new navigation |
|---|---|---|---|
| Market Pulse | Market Pulse `/` | Overview › Market Pulse | stays (standalone page) |
| What Changed | What Changed `/what-changed` | Overview › What changed | stays (standalone page) |
| Oil Market Overview | Oil Market Overview `/oil-market` | Overview › Assessment & physical confirmation › Oil market assessment | → `/desk/overview/assessment#oil-market` |
| Inventory Intelligence | Inventory Intelligence `/inventories` | Fundamentals › Inventory intelligence | stays (standalone page) |
| Supply & Demand | Supply & Demand `/supply-demand` | Fundamentals › Global balance › Supply & demand monitor | → `/desk/fundamentals/global-balance#supply-demand` |
| Positioning & Risk | Positioning & Risk `/risk` | Trading & Risk › Portfolio & risk › Positioning & portfolio risk | → `/desk/trading/risk#risk` |
| Market Structure | Market Structure `/market-structure` | Financial Markets › Curves & market structure › Market structure | → `/desk/financial/curves#market-structure` |
| Signal Monitor | Signal Monitor `/signals` | Trading & Risk › Signal monitor | stays (standalone page) |
| Signal Research | Signal Research `/signals/research` | Research › Signals & features › Candidate signal research | → `/desk/research/signal-research#signal-research` |
| Energy | Overview `/energy` | Fundamentals › Global balance › Global energy statistics | → `/desk/fundamentals/global-balance#energy-global` |
|  | Countries `/energy/countries` | Fundamentals › Country profiles › Country profiles | → `/desk/fundamentals/countries#energy-countries` |
|  | Oil `/energy/oil` | Fundamentals › Global balance › Global energy statistics | → `/desk/fundamentals/global-balance#energy-global` |
|  | Production `/energy/production` | Fundamentals › Production, OPEC+ & drilling › Production by country | → `/desk/fundamentals/production#energy-production` |
|  | Supply `/energy/supply` | Fundamentals › Production, OPEC+ & drilling › Production by country | → `/desk/fundamentals/production#energy-production` |
|  | Demand `/energy/consumption` | Fundamentals › Demand, refining & products › Consumption by country | → `/desk/fundamentals/demand#energy-consumption` |
|  | Products `/energy/products` | Fundamentals › Demand, refining & products › Refining & product statistics | → `/desk/fundamentals/demand#energy-refining` |
|  | Trade `/energy/trade` | Physical Markets › Trade flows › Customs, bilateral & petroleum trade | → `/desk/physical/trade#energy-trade` |
|  | Refining `/energy/refining` | Fundamentals › Demand, refining & products › Refining & product statistics | → `/desk/fundamentals/demand#energy-refining` |
|  | Inventories `/energy/inventories` | Fundamentals › Global & regional inventories › Regional & country stocks | → `/desk/fundamentals/global-inventories#energy-inventories` |
|  | Shipping `/energy/shipping` | Physical Markets › Shipping & chokepoints › Ports & chokepoints | → `/desk/physical/shipping#ports` |
|  | Aviation `/energy/aviation` | Fundamentals › Demand, refining & products › Aviation activity | → `/desk/fundamentals/demand#aviation` |
|  | Drilling `/energy/drilling` | Fundamentals › Production, OPEC+ & drilling › Drilling & productivity | → `/desk/fundamentals/production#drilling` |
|  | Gas & LNG `/energy/gas-lng` | Fundamentals › Gas, LNG & long-term energy › Gas & LNG | → `/desk/fundamentals/gas-long-term#gas` |
|  | Weather `/energy/weather` | Physical Markets › Disruptions & weather › Weather & storms | → `/desk/physical/disruptions#weather` |
|  | Gulf Supply Disruptions `/energy/gulf-supply-disruptions` | Physical Markets › Disruptions & weather › Weather & storms | → `/desk/physical/disruptions#weather` |
|  | Macro `/energy/macro` | Financial Markets › Macro & relative markets › Macro & structural | → `/desk/financial/macro#energy-macro` |
|  | Long-term `/energy/long-term` | Fundamentals › Gas, LNG & long-term energy › Long-term energy | → `/desk/fundamentals/gas-long-term#long-term` |
|  | Prices `/energy/prices` | Financial Markets › Prices › Price series explorer | → `/desk/financial/prices#energy-prices` |
|  | Positioning `/energy/positioning` | Financial Markets › Positioning (COT) › Positioning series explorer | → `/desk/financial/positioning#energy-positioning` |
|  | Data Sources `/energy/data-sources` | Administration › Sources & collection › Energy dataset health | → `/desk/admin/collection#energy-data-sources` |
| Physical Flows & Disruptions | Physical Flows & Disruptions `/physical` | Physical Markets › Disruptions & weather › Disruptions & evidence | → `/desk/physical/disruptions#physical` |
| Hormuz & Gulf Oil Flows | Hormuz & Gulf Oil Flows `/gulf-flows` | Physical Markets › Shipping & chokepoints › Hormuz & Gulf oil flows | → `/desk/physical/shipping#gulf-flows` |
| Experimental AIS | Experimental AIS `/tanker-activity` | Physical Markets › Shipping & chokepoints › Experimental AIS | → `/desk/physical/shipping#ais` |
| Events & Catalysts | Events & Catalysts `/catalysts` | Market Intelligence › Events & catalysts › Catalyst tracker | → `/desk/intelligence/events#catalysts` |
| Events | Events `/events` | Market Intelligence › Events & catalysts › Releases & consensus | → `/desk/intelligence/events#releases` |
| Event Studies | Event Studies `/event-studies` | Research › Price, seasonal & event studies › Release reaction studies | → `/desk/research/price-studies#event-studies` |
| EIA | Global Oil Balance & Forecasts `/eia/global-balance` | Fundamentals › Global balance › STEO balance & forecasts | → `/desk/fundamentals/global-balance#steo` |
|  | Overview `/eia/overview` | Fundamentals › US inventories › US weekly stocks (EIA) | → `/desk/fundamentals/us-inventories#eia-stocks` |
|  | Crude Stocks `/eia/crude-stocks` | Fundamentals › US inventories › US weekly stocks (EIA) | → `/desk/fundamentals/us-inventories#eia-stocks` |
|  | Supply / Demand `/eia/supply-demand` | Fundamentals › US inventories › Crude flows vs stock change | → `/desk/fundamentals/us-inventories#eia-flows` |
|  | Cushing `/eia/cushing` | Fundamentals › US inventories › US weekly stocks (EIA) | → `/desk/fundamentals/us-inventories#eia-stocks` |
|  | Production `/eia/production` | Fundamentals › Production, OPEC+ & drilling › US weekly production (EIA) | → `/desk/fundamentals/production#eia-production` |
|  | Imports / Exports `/eia/imports` | Physical Markets › Trade flows › US crude imports & exports (EIA) | → `/desk/physical/trade#us-trade` |
|  | Refineries `/eia/refinery-inputs` | Fundamentals › Demand, refining & products › US refinery operations (EIA) | → `/desk/fundamentals/demand#eia-refinery` |
|  | Gasoline `/eia/gasoline` | Fundamentals › US inventories › US weekly stocks (EIA) | → `/desk/fundamentals/us-inventories#eia-stocks` |
|  | Distillates `/eia/distillates` | Fundamentals › US inventories › US weekly stocks (EIA) | → `/desk/fundamentals/us-inventories#eia-stocks` |
|  | Jet Fuel `/eia/jet-fuel` | Fundamentals › Demand, refining & products › US product supplied (EIA) | → `/desk/fundamentals/demand#us-supplied` |
|  | SPR `/eia/spr` | Fundamentals › US inventories › US weekly stocks (EIA) | → `/desk/fundamentals/us-inventories#eia-stocks` |
|  | PADD 2 / PADD 3 `/eia/padd2` | Fundamentals › US inventories › US weekly stocks (EIA) | → `/desk/fundamentals/us-inventories#eia-stocks` |
|  | Natural Gas Storage `/eia/gas-storage` | Natural gas › Storage › US working gas storage (EIA) | → `/commodities/natural-gas/storage#us-storage` |
| OPEC / Targets | OPEC / Targets `/opec` | Fundamentals › Production, OPEC+ & drilling › OPEC & OPEC+ | → `/desk/fundamentals/production#opec` |
| China Trade | China Trade `/china-trade` | Physical Markets › Trade flows › China trade | → `/desk/physical/trade#china-trade` |
| China Products | China Products `/china-products` | Fundamentals › Global & regional inventories › China product stocks | → `/desk/fundamentals/global-inventories#china-products` |
| COT | Overview `/cot` | Financial Markets › Positioning (COT) › COT overview & speculative basket | → `/desk/financial/positioning#cot-overview` |
|  | Positioning `/cot/wti/positioning` | Financial Markets › Positioning (COT) › By instrument | → `/desk/financial/positioning#cot-views` |
|  | Managed Money `/cot/wti/managed-money` | Financial Markets › Positioning (COT) › By instrument | → `/desk/financial/positioning#cot-views` |
|  | Producers `/cot/wti/producers` | Financial Markets › Positioning (COT) › By instrument | → `/desk/financial/positioning#cot-views` |
|  | Swap Dealers `/cot/wti/swap-dealers` | Financial Markets › Positioning (COT) › By instrument | → `/desk/financial/positioning#cot-views` |
|  | Long vs Short `/cot/wti/long-vs-short` | Financial Markets › Positioning (COT) › By instrument | → `/desk/financial/positioning#cot-views` |
|  | Extremes `/cot/wti/extremes` | Financial Markets › Positioning (COT) › By instrument | → `/desk/financial/positioning#cot-views` |
|  | Open Interest `/cot/wti/open-interest` | Financial Markets › Positioning (COT) › By instrument | → `/desk/financial/positioning#cot-views` |
| JODI | Global Overview `/jodi/overview` | Fundamentals › Global balance › JODI global | → `/desk/fundamentals/global-balance#jodi-global` |
|  | Production `/jodi/production` | Fundamentals › Production, OPEC+ & drilling › JODI production | → `/desk/fundamentals/production#jodi-production` |
|  | Demand `/jodi/demand` | Fundamentals › Demand, refining & products › JODI demand | → `/desk/fundamentals/demand#jodi-demand` |
|  | Exports `/jodi/exports` | Physical Markets › Trade flows › JODI trade | → `/desk/physical/trade#jodi-trade` |
|  | Imports `/jodi/imports` | Physical Markets › Trade flows › JODI trade | → `/desk/physical/trade#jodi-trade` |
|  | Product Trade `/jodi/product-trade` | Physical Markets › Trade flows › JODI trade | → `/desk/physical/trade#jodi-trade` |
|  | Inventories `/jodi/inventories` | Fundamentals › Global & regional inventories › JODI inventories | → `/desk/fundamentals/global-inventories#jodi-inventories` |
|  | Refinery Intake `/jodi/refinery-intake` | Fundamentals › Demand, refining & products › JODI refinery intake | → `/desk/fundamentals/demand#jodi-refinery` |
|  | Country Explorer `/jodi/country/US` | Fundamentals › Country profiles › JODI country explorer | → `/desk/fundamentals/countries#jodi-country` |
|  | Balance `/jodi/balance` | Fundamentals › Global balance › JODI global | → `/desk/fundamentals/global-balance#jodi-global` |
| Rig Count | Oil `/rigs/oil` | Fundamentals › Production, OPEC+ & drilling › Rig counts | → `/desk/fundamentals/production#rigs` |
|  | Gas `/rigs/gas` | Fundamentals › Production, OPEC+ & drilling › Rig counts | → `/desk/fundamentals/production#rigs` |
|  | Total `/rigs/total` | Fundamentals › Production, OPEC+ & drilling › Rig counts | → `/desk/fundamentals/production#rigs` |
| Markets | WTI `/markets/wti` | Financial Markets › Prices › Spot prices | → `/desk/financial/prices#spot` |
|  | Brent `/markets/brent` | Financial Markets › Prices › Spot prices | → `/desk/financial/prices#spot` |
|  | Brent–WTI Spread `/markets/spread` | Financial Markets › Prices › Spot prices | → `/desk/financial/prices#spot` |
|  | U.S. Dollar `/markets/usd` | Financial Markets › Macro & relative markets › U.S. dollar | → `/desk/financial/macro#usd` |
|  | Henry Hub Gas `/markets/henry-hub` | Natural gas › Henry Hub spot | stays (standalone page) |
| Pricing / Spreads | Pricing / Spreads `/pricing` | Financial Markets › Prices › Pricing, spreads & cracks | → `/desk/financial/prices#pricing` |
| Seasonality | Seasonality `/seasonality` | Research › Price, seasonal & event studies › WTI seasonality | → `/desk/research/price-studies#seasonality` |
| Charts | Charts `/charts` | Data Explorer › Explore by source › Chart builder & gallery | → `/desk/explorer/sources#charts` |
| Options Flow | Overview `/options-flow/overview` | Financial Markets › Options › CL options | → `/desk/financial/options#options` |
|  | Volatility `/options-flow/volatility` | Financial Markets › Options › CL options | → `/desk/financial/options#options` |
|  | Trading `/options-flow/trading` | Financial Markets › Options › CL options | → `/desk/financial/options#options` |
|  | OI & Volume `/options-flow/oi-volume` | Financial Markets › Options › CL options | → `/desk/financial/options#options` |
|  | Gamma `/options-flow/gamma` | Financial Markets › Options › CL options | → `/desk/financial/options#options` |
|  | Portfolio `/options-flow/portfolio` | Trading & Risk › Portfolio & risk › Options portfolio | → `/desk/trading/risk#portfolio` |
|  | Data & Sync `/options-flow/sync` | Administration › Sources & collection › Options collection | → `/desk/admin/collection#options-sync` |
| Model / Features | Standardized Z-Scores `/model/zscores` | Research › Signals & features › Features | → `/desk/research/signal-research#model` |
|  | Feature Explorer `/model/features` | Research › Signals & features › Features | → `/desk/research/signal-research#model` |
| Data Sources | Data Sources `/data-sources` | Administration › Sources & collection › Sources & quality | → `/desk/admin/collection#data-sources` |
| Data Recovery | Data Recovery `/data-recovery` | Administration › Recovery | stays (standalone page) |
| Market Intelligence | Drivers `/market-intelligence/drivers` | Market Intelligence › Drivers, prediction markets & scenarios › Market intelligence | → `/desk/intelligence/drivers#market-intelligence` |
|  | Polymarket `/market-intelligence/polymarket` | Market Intelligence › Drivers, prediction markets & scenarios › Market intelligence | → `/desk/intelligence/drivers#market-intelligence` |
|  | Scenarios `/market-intelligence/scenarios` | Market Intelligence › Drivers, prediction markets & scenarios › Market intelligence | → `/desk/intelligence/drivers#market-intelligence` |
|  | Physical Markets `/market-intelligence/physical` | Physical Markets › Disruptions & weather › Physical observations | → `/desk/physical/disruptions#observations` |

## After: areas and pages

### Overview

What is moving the oil market, what changed since you last looked, and the prepared assessment.

- **Market Pulse** — standalone page `/` (classic: Market Pulse). Factor overview, candidate signals, ranked changes, catalysts and releases, bull vs bear evidence, readings and trading implications.
- **What changed** — standalone page `/what-changed` (classic: What Changed). Ranked change feed by tier and category, source freshness and key-series sparklines.
- **Assessment & physical confirmation** — subject page `/desk/overview/assessment`, 2 blocks from 1 classic tab and 1 moved panel
  - Physical market confirmation — panel moved from Market Pulse (`#physical-confirmation`)
  - Oil market assessment — `/oil-market` (classic: Oil Market Overview); also `/oil-market/…`

### Fundamentals

Reported supply, demand, balances and inventories, whichever agency publishes them.

- **Global balance** — subject page `/desk/fundamentals/global-balance`, 5 blocks from 4 classic tabs and 1 moved panel
  - Global oil supply/demand balance — panel moved from Market Pulse (`#global-balance`)
  - Supply & demand monitor — `/supply-demand` (classic: Supply & Demand)
  - STEO balance & forecasts — `/eia/global-balance` (classic: EIA)
  - JODI global — 2 views: `/jodi/balance`, `/jodi/overview` (classic: JODI)
  - Global energy statistics — 2 views: `/energy`, `/energy/oil` (classic: Energy)
- **Production, OPEC+ & drilling** — subject page `/desk/fundamentals/production`, 9 blocks from 5 classic tabs and 3 moved panels
  - US production & growth — panel moved from Market Pulse (`#us-production`)
  - US weekly production (EIA) — `/eia/production` (classic: EIA)
  - US oil-directed rig count — panel moved from Market Pulse (`#oil-rigs`)
  - Rig counts — 3 views: `/rigs/oil`, `/rigs/gas`, `/rigs/total` (classic: Rig Count); also `/rigs/…`
  - Drilling & productivity — `/energy/drilling` (classic: Energy)
  - Country production growth — panel moved from Market Pulse (`#country-production`)
  - OPEC & OPEC+ — `/opec` (classic: OPEC / Targets)
  - Production by country — 2 views: `/energy/production`, `/energy/supply` (classic: Energy)
  - JODI production — `/jodi/production` (classic: JODI)
- **Demand, refining & products** — subject page `/desk/fundamentals/demand`, 7 blocks from 3 classic tabs
  - US product supplied (EIA) — 3 views: `/eia/gasoline-demand`, `/eia/distillate-demand`, `/eia/jet-fuel` (classic: EIA)
  - US refinery operations (EIA) — 2 views: `/eia/refinery-inputs`, `/eia/refinery-utilization` (classic: EIA)
  - Consumption by country — `/energy/consumption` (classic: Energy)
  - JODI demand — `/jodi/demand` (classic: JODI)
  - Aviation activity — `/energy/aviation` (classic: Energy)
  - JODI refinery intake — `/jodi/refinery-intake` (classic: JODI)
  - Refining & product statistics — 2 views: `/energy/refining`, `/energy/products` (classic: Energy)
- **Inventory intelligence** — standalone page `/inventories` (classic: Inventory Intelligence). Are inventories tightening? API vs EIA, crude, products, SPR, OECD/global, regional and EU stocks, WPSR surprises.
- **US inventories** — subject page `/desk/fundamentals/us-inventories`, 5 blocks from 1 classic tab and 3 moved panels
  - US weekly stocks (EIA) — 8 views: `/eia/overview`, `/eia/crude-stocks`, `/eia/cushing`, `/eia/spr`, `/eia/padd2`, `/eia/padd3`, `/eia/gasoline`, `/eia/distillates` (classic: EIA)
  - US petroleum inventory detail — panel moved from Market Pulse (`#us-inventory-detail`)
  - US physical flows & SPR — panel moved from Market Pulse (`#us-physical-flows`)
  - Crude flows vs stock change — `/eia/supply-demand` (classic: EIA)
  - Inventory build/draw seasonality — panel moved from Seasonality (`/seasonality#inventory-build-draw`)
- **Global & regional inventories** — subject page `/desk/fundamentals/global-inventories`, 5 blocks from 3 classic tabs and 2 moved panels
  - International oil inventories — panel moved from Market Pulse (`#international-inventories`)
  - Regional product inventories — panel moved from Market Pulse (`#regional-product-inventories`)
  - Regional & country stocks — `/energy/inventories` (classic: Energy)
  - JODI inventories — `/jodi/inventories` (classic: JODI)
  - China product stocks — `/china-products` (classic: China Products)
- **Country profiles** — subject page `/desk/fundamentals/countries`, 2 blocks from 2 classic tabs
  - Country profiles — `/energy/countries` (classic: Energy); also `/energy/countries/…`
  - JODI country explorer — `/jodi/country/US` (classic: JODI); also `/jodi/country/…`
- **Gas, LNG & long-term energy** — subject page `/desk/fundamentals/gas-long-term`, 2 blocks from 1 classic tab
  - Gas & LNG — `/energy/gas-lng` (classic: Energy); also `/energy/gas-lng/…`
  - Long-term energy — `/energy/long-term` (classic: Energy)

### Physical Markets

Trade flows, shipping, disruptions and weather: evidence of oil moving or not moving.

- **Trade flows** — subject page `/desk/physical/trade`, 5 blocks from 4 classic tabs and 1 moved panel
  - Global oil trade flows — panel moved from Market Pulse (`#global-trade-flows`)
  - US crude imports & exports (EIA) — 2 views: `/eia/imports`, `/eia/exports` (classic: EIA)
  - JODI trade — 3 views: `/jodi/imports`, `/jodi/exports`, `/jodi/product-trade` (classic: JODI)
  - China trade — `/china-trade` (classic: China Trade)
  - Customs, bilateral & petroleum trade — `/energy/trade` (classic: Energy)
- **Shipping & chokepoints** — subject page `/desk/physical/shipping`, 4 blocks from 3 classic tabs and 1 moved panel
  - Hormuz supply disruption summary — panel moved from Market Pulse (`#hormuz`)
  - Hormuz & Gulf oil flows — `/gulf-flows` (classic: Hormuz & Gulf Oil Flows)
  - Ports & chokepoints — `/energy/shipping` (classic: Energy); also `/energy/shipping/…`
  - Experimental AIS — `/tanker-activity` (classic: Experimental AIS)
- **Disruptions & weather** — subject page `/desk/physical/disruptions`, 3 blocks from 3 classic tabs
  - Disruptions & evidence — `/physical` (classic: Physical Flows & Disruptions)
  - Physical observations — `/market-intelligence/physical` (classic: Market Intelligence)
  - Weather & storms — 2 views: `/energy/weather`, `/energy/gulf-supply-disruptions` (classic: Energy)

### Financial Markets

Prices, curves and spreads, positioning, options and macro context.

- **Prices** — subject page `/desk/financial/prices`, 6 blocks from 3 classic tabs and 3 moved panels
  - Latest prices — panel (new)
  - WTI price vs futures structure — panel moved from Market Pulse (`#wti-structure`)
  - Oil price this week — panel moved from Market Pulse (`#weekly-price`)
  - Spot prices — 3 views: `/markets/wti`, `/markets/brent`, `/markets/spread` (classic: Markets)
  - Pricing, spreads & cracks — `/pricing` (classic: Pricing / Spreads)
  - Price series explorer — `/energy/prices` (classic: Energy)
- **Curves & market structure** — subject page `/desk/financial/curves`, 2 blocks from 1 classic tab and 1 moved panel
  - Market structure — `/market-structure` (classic: Market Structure)
  - WTI futures curve & curve change — panel moved from Market Pulse (`#forward-curve`)
- **Positioning (COT)** — subject page `/desk/financial/positioning`, 3 blocks from 2 classic tabs
  - COT overview & speculative basket — `/cot` (classic: COT)
  - By instrument — 7 views: `/cot/wti/positioning`, `/cot/wti/managed-money`, `/cot/wti/producers`, `/cot/wti/swap-dealers`, `/cot/wti/long-vs-short`, `/cot/wti/extremes`, `/cot/wti/open-interest` (classic: COT); also `/cot/*/*/…`
  - Positioning series explorer — `/energy/positioning` (classic: Energy)
- **Options** — subject page `/desk/financial/options`, 1 block from 1 classic tab
  - CL options — 5 views: `/options-flow/overview`, `/options-flow/volatility`, `/options-flow/trading`, `/options-flow/oi-volume`, `/options-flow/gamma` (classic: Options Flow); also `/options-flow/…`
- **Macro & relative markets** — subject page `/desk/financial/macro`, 3 blocks from 2 classic tabs and 1 moved panel
  - U.S. dollar — `/markets/usd` (classic: Markets)
  - WTI vs oil equities (XOP) — panel moved from Market Pulse (`#wti-xop`)
  - Macro & structural — `/energy/macro` (classic: Energy)

### Market Intelligence

Catalysts, released data vs consensus, market drivers, prediction markets and scenarios.

- **Events & catalysts** — subject page `/desk/intelligence/events`, 2 blocks from 2 classic tabs
  - Catalyst tracker — `/catalysts` (classic: Events & Catalysts); also `/catalysts/…`
  - Releases & consensus — `/events` (classic: Events)
- **Drivers, prediction markets & scenarios** — subject page `/desk/intelligence/drivers`, 1 block from 1 classic tab
  - Market intelligence — 3 views: `/market-intelligence/drivers`, `/market-intelligence/polymarket`, `/market-intelligence/scenarios` (classic: Market Intelligence); also `/market-intelligence/…`

### Research

Studies and descriptive statistics. Several are null results, labelled as such on their pages.

- **Price, seasonal & event studies** — subject page `/desk/research/price-studies`, 3 blocks from 2 classic tabs and 1 moved panel
  - WTI seasonality — `/seasonality` (classic: Seasonality)
  - WTI spot price vs. selected U.S. petroleum stocks — panel moved from Market Pulse (`#wti-big-four`)
  - Release reaction studies — `/event-studies` (classic: Event Studies)
- **Positioning & hedger studies** — subject page `/desk/research/positioning-studies`, 3 blocks from 0 classic tabs and 3 moved panels
  - Managed money momentum model — panel moved from Market Pulse (`#positioning-model`)
  - COT positioning predictability — panel moved from Market Pulse (`#positioning-research`)
  - Inventory hedger behaviour — panel moved from Market Pulse (`#inventory-hedger`)
- **Signals & features** — subject page `/desk/research/signal-research`, 2 blocks from 2 classic tabs
  - Candidate signal research — `/signals/research` (classic: Signal Research)
  - Features — 2 views: `/model/zscores`, `/model/features` (classic: Model / Features); also `/model/…`

### Trading & Risk

Live signals, options positions and portfolio risk.

- **Signal monitor** — standalone page `/signals` (classic: Signal Monitor). Live rule states, transitions and supporting/contradicting evidence.
- **Portfolio & risk** — subject page `/desk/trading/risk`, 2 blocks from 2 classic tabs
  - Positioning & portfolio risk — `/risk` (classic: Positioning & Risk)
  - Options portfolio — `/options-flow/portfolio` (classic: Options Flow)

### Data Explorer (utility)

Every source-native view with its full controls, grouped by publisher. Subject pages show the same views in context.

- **Explore by source** — subject page `/desk/explorer/sources`, 11 blocks from 6 classic tabs (second placement: old URLs open the primary home)
  - Energy catalog — 22 views: `/energy`, `/energy/countries`, `/energy/oil`, `/energy/production`, `/energy/supply`, `/energy/consumption`, `/energy/products`, `/energy/trade`, `/energy/refining`, `/energy/inventories`, `/energy/shipping`, `/energy/aviation`, `/energy/drilling`, `/energy/gas-lng`, `/energy/gas-lng/us-monthly`, `/energy/weather`, `/energy/gulf-supply-disruptions`, `/energy/macro`, `/energy/long-term`, `/energy/prices`, `/energy/positioning`, `/energy/data-sources` (classic: Energy); also `/energy/…`
  - EIA — 18 views: `/eia/overview`, `/eia/crude-stocks`, `/eia/cushing`, `/eia/spr`, `/eia/padd2`, `/eia/padd3`, `/eia/gasoline`, `/eia/distillates`, `/eia/production`, `/eia/imports`, `/eia/exports`, `/eia/refinery-inputs`, `/eia/refinery-utilization`, `/eia/gasoline-demand`, `/eia/distillate-demand`, `/eia/jet-fuel`, `/eia/supply-demand`, `/eia/global-balance` (classic: EIA); also `/eia/…`
  - JODI — 10 views: `/jodi/overview`, `/jodi/production`, `/jodi/demand`, `/jodi/exports`, `/jodi/imports`, `/jodi/product-trade`, `/jodi/inventories`, `/jodi/refinery-intake`, `/jodi/country/US`, `/jodi/balance` (classic: JODI); also `/jodi/…`
  - Publisher market series — 4 views: `/markets/wti`, `/markets/brent`, `/markets/spread`, `/markets/usd` (classic: Markets); also `/markets/…`
  - Metals fundamentals — 3 views: `/commodities/copper/fundamentals`, `/commodities/gold/fundamentals`, `/commodities/silver/fundamentals` (classic: (not in the classic menu))
  - CFTC Bank Participation Reports — 2 views: `/commodities/gold/bank-participation`, `/commodities/silver/bank-participation` (classic: (not in the classic menu))
  - Listed equity prices — `/equities/instruments` (classic: (not in the classic menu))
  - Listed equity options — `/equities/options` (classic: (not in the classic menu))
  - SEC fund portfolios and flows — `/equities/etfs` (classic: (not in the classic menu))
  - Equity company research — `/equities/companies` (classic: (not in the classic menu))
  - Chart builder & gallery — 2 views: `/charts`, `/charts/gallery` (classic: Charts); also `/charts/…`

### QuantLab (utility)

How signals, features and events related to later prices, with baselines and uncertainty.

- **Overview** — standalone page `/quantlab` (classic: (not in the classic menu)). Research tools, and conditional, release, cross-market, strategy and analog studies.
- **Signal Research** — standalone page `/quantlab/signals` (classic: (not in the classic menu)). What followed a signal or feature value across instruments, timeframes and forward horizons.
- **Strategies** — standalone page `/quantlab/strategies` (classic: (not in the classic menu)). Trading rules built from research signals, with sizing, risk limits and a backtest on stored prices.
- **Backtests** — standalone page `/quantlab/backtests` (classic: (not in the classic menu)). Completed strategy tests, and strategies side by side across instruments and timeframes.
- **Signal Library** — standalone page `/quantlab/library` (classic: (not in the classic menu)). Every registered signal and forward outcome, with parameters and data requirements.
- **Saved Research** — standalone page `/quantlab/saved` (classic: (not in the classic menu)). Saved configurations to rename, duplicate, rerun and compare.

### Administration (utility)

Source health, collection status and recovery actions.

- **Plugins** — standalone page `/settings/plugins` (classic: (not in the classic menu)). Install and manage research plugins.
- **Appearance** — standalone page `/settings/appearance` (classic: (not in the classic menu)). Choose the dashboard theme.
- **Data Sources** — standalone page `/settings/data-sources` (classic: (not in the classic menu)). Provider collection switches and licensing information.
- **Application** — standalone page `/settings/application` (classic: (not in the classic menu)). Credentials, broker connections and collection options.
- **AI Research** — standalone page `/settings/ai` (classic: (not in the classic menu)). Model providers, data disclosure, limits and MCP access.
- **Storage & Recovery** — standalone page `/storage` (classic: (not in the classic menu)). Storage locations, backups, restore and moving to another computer.
- **Volatility collection** — standalone page `/settings/volatility-collection` (classic: (not in the classic menu)). Manage the daily volatility collection watchlist.
- **Sources & collection** — subject page `/desk/admin/collection`, 4 blocks from 4 classic tabs
  - Sources & quality — `/data-sources` (classic: Data Sources)
  - Energy dataset health — `/energy/data-sources` (classic: Energy)
  - Equities collection — `/equities/collection` (classic: (not in the classic menu))
  - Options collection — `/options-flow/sync` (classic: Options Flow)
- **Recovery** — standalone page `/data-recovery` (classic: Data Recovery). Manual recovery tasks, uploads and logs.

## Consolidated pages

Subject pages that combine pages from more than one classic tab, or that receive moved panels. "Views" counts the existing pages (tabs of a block) shown on the page.

| Subject page | Views | Combines classic tabs | Moved panels |
|---|---|---|---|
| Overview › Assessment & physical confirmation | 1 | Oil Market Overview | Physical market confirmation |
| Fundamentals › Global balance | 6 | Supply & Demand, EIA, JODI, Energy | Global oil supply/demand balance |
| Fundamentals › Production, OPEC+ & drilling | 9 | EIA, Rig Count, Energy, OPEC / Targets, JODI | US production & growth, US oil-directed rig count, Country production growth |
| Fundamentals › Demand, refining & products | 11 | EIA, Energy, JODI | — |
| Fundamentals › US inventories | 9 | EIA | US petroleum inventory detail, US physical flows & SPR, Inventory build/draw seasonality |
| Fundamentals › Global & regional inventories | 3 | Energy, JODI, China Products | International oil inventories, Regional product inventories |
| Fundamentals › Country profiles | 2 | Energy, JODI | — |
| Physical Markets › Trade flows | 7 | EIA, JODI, China Trade, Energy | Global oil trade flows |
| Physical Markets › Shipping & chokepoints | 3 | Hormuz & Gulf Oil Flows, Energy, Experimental AIS | Hormuz supply disruption summary |
| Physical Markets › Disruptions & weather | 4 | Physical Flows & Disruptions, Market Intelligence, Energy | — |
| Financial Markets › Prices | 5 | Markets, Pricing / Spreads, Energy | Latest prices, WTI price vs futures structure, Oil price this week |
| Financial Markets › Curves & market structure | 1 | Market Structure | WTI futures curve & curve change |
| Financial Markets › Positioning (COT) | 9 | COT, Energy | — |
| Financial Markets › Macro & relative markets | 2 | Markets, Energy | WTI vs oil equities (XOP) |
| Market Intelligence › Events & catalysts | 2 | Events & Catalysts, Events | — |
| Research › Price, seasonal & event studies | 2 | Seasonality, Event Studies | WTI spot price vs. selected U.S. petroleum stocks |
| Research › Positioning & hedger studies | 0 | — | Managed money momentum model, COT positioning predictability, Inventory hedger behaviour |
| Research › Signals & features | 3 | Signal Research, Model / Features | — |
| Trading & Risk › Portfolio & risk | 2 | Positioning & Risk, Options Flow | — |

Pages from a single classic tab, kept together without moved panels: Fundamentals › Gas, LNG & long-term energy (Energy, 2 views); Financial Markets › Options (Options Flow, 5 views); Market Intelligence › Drivers, prediction markets & scenarios (Market Intelligence, 3 views).

## Remaining standalone pages

| Page | URL | Why it is not combined |
|---|---|---|
| Overview › Market Pulse | `/` | The home page: a summary across every subject that links to the detailed charts on their subject pages. |
| Overview › What changed | `/what-changed` | A cross-subject feed of changes since each source's last release; it belongs to no single subject. |
| Fundamentals › Inventory intelligence | `/inventories` | The inventory overview across US, regional and global stocks; the US and global subject pages hold the source detail it links to. |
| Trading & Risk › Signal monitor | `/signals` | A live monitoring page checked on its own; candidate signal research is under Research. |
| QuantLab › Overview | `/quantlab` | Studies share one form and their saved runs. |
| QuantLab › Signal Research | `/quantlab/signals` | A configuration, its background job and results share one page and one link. |
| QuantLab › Strategies | `/quantlab/strategies` | The rules, their saved versions and a test result share one page. |
| QuantLab › Backtests | `/quantlab/backtests` | Compares runs of many strategies and markets. |
| QuantLab › Signal Library | `/quantlab/library` | The catalog belongs to no single market. |
| QuantLab › Saved Research | `/quantlab/saved` | Private configurations of this installation. |
| Administration › Plugins | `/settings/plugins` | Installation settings. |
| Administration › Appearance | `/settings/appearance` | The theme applies across the dashboard. |
| Administration › Data Sources | `/settings/data-sources` | Existing observations remain available when collection is paused. |
| Administration › Application | `/settings/application` | Saved values take priority over the environment. |
| Administration › AI Research | `/settings/ai` | Chat and the MCP server share one set of read-only tools. |
| Administration › Storage & Recovery | `/storage` | Filesystem and backup status is useful independently of collector status. |
| Administration › Volatility collection | `/settings/volatility-collection` | Review per-instrument freshness, expected sessions and provider failures. |
| Administration › Recovery | `/data-recovery` | Runs state-changing recovery actions; kept apart from read-only pages. |

## Market Pulse split

With the new navigation, Market Pulse keeps:

- Header: WTI chip and horizon control (short / swing / long)
- Summary age and last-known-good notice
- Factor overview cards
- Candidate signals (links to Signal monitor)
- Portfolio risk context
- Ranked changes
- Upcoming catalysts
- Confirmed releases
- Bull vs bear evidence
- Readings & why they differ
- Trading implications
- Data quality, freshness and methodology
- Detailed charts: one link per moved panel, grouped by subject page (new)

Panels moved off Market Pulse and Seasonality (old anchors such as `/#global-balance` redirect to the panel):

| Panel | Old location | New home |
|---|---|---|
| WTI price vs futures structure | `#wti-structure` | Financial Markets › Prices (`/desk/financial/prices#wti-structure`) |
| Oil price this week | `#weekly-price` | Financial Markets › Prices (`/desk/financial/prices#weekly-price`) |
| WTI futures curve & curve change | `#forward-curve` | Financial Markets › Curves & market structure (`/desk/financial/curves#forward-curve`) |
| WTI vs oil equities (XOP) | `#wti-xop` | Financial Markets › Macro & relative markets (`/desk/financial/macro#wti-xop`) |
| Global oil supply/demand balance | `#global-balance` | Fundamentals › Global balance (`/desk/fundamentals/global-balance#global-balance`) |
| International oil inventories | `#international-inventories` | Fundamentals › Global & regional inventories (`/desk/fundamentals/global-inventories#international-inventories`) |
| US petroleum inventory detail | `#us-inventory-detail` | Fundamentals › US inventories (`/desk/fundamentals/us-inventories#us-inventory-detail`) |
| Regional product inventories | `#regional-product-inventories` | Fundamentals › Global & regional inventories (`/desk/fundamentals/global-inventories#regional-product-inventories`) |
| US physical flows & SPR | `#us-physical-flows` | Fundamentals › US inventories (`/desk/fundamentals/us-inventories#us-physical-flows`) |
| WTI spot price vs. selected U.S. petroleum stocks | `#wti-big-four` | Research › Price, seasonal & event studies (`/desk/research/price-studies#wti-big-four`) |
| Managed money momentum model | `#positioning-model` | Research › Positioning & hedger studies (`/desk/research/positioning-studies#positioning-model`) |
| COT positioning predictability | `#positioning-research` | Research › Positioning & hedger studies (`/desk/research/positioning-studies#positioning-research`) |
| Inventory hedger behaviour | `#inventory-hedger` | Research › Positioning & hedger studies (`/desk/research/positioning-studies#inventory-hedger`) |
| US oil-directed rig count | `#oil-rigs` | Fundamentals › Production, OPEC+ & drilling (`/desk/fundamentals/production#oil-rigs`) |
| US production & growth | `#us-production` | Fundamentals › Production, OPEC+ & drilling (`/desk/fundamentals/production#us-production`) |
| Country production growth | `#country-production` | Fundamentals › Production, OPEC+ & drilling (`/desk/fundamentals/production#country-production`) |
| Global oil trade flows | `#global-trade-flows` | Physical Markets › Trade flows (`/desk/physical/trade#global-trade-flows`) |
| Physical market confirmation | `#physical-confirmation` | Overview › Assessment & physical confirmation (`/desk/overview/assessment#physical-confirmation`) |
| Hormuz supply disruption summary | `#hormuz` | Physical Markets › Shipping & chokepoints (`/desk/physical/shipping#hormuz`) |
| Inventory build/draw seasonality | `/seasonality#inventory-build-draw` | Fundamentals › US inventories (`/desk/fundamentals/us-inventories#inventory-build-draw`) |
| Speculative oil positioning (same component as the COT overview) | `#speculative-oil-positioning` | Financial Markets › Positioning (COT) › COT overview & speculative basket (`/cot#speculative-oil-positioning`) |

## Routes outside the classic menu

Deep links and parameterised routes, and where each opens. For a parameterised route, values listed in the navigation open their subject page (`/eia/cushing` → US inventories); the row shows where any other value opens.

| Route | Home |
|---|---|
| `/quantlab` | QuantLab › Overview |
| `/quantlab/signals` | QuantLab › Signal Research |
| `/quantlab/strategies` | QuantLab › Strategies |
| `/quantlab/backtests` | QuantLab › Backtests |
| `/quantlab/library` | QuantLab › Signal Library |
| `/quantlab/saved` | QuantLab › Saved Research |
| `/oil-market/evidence/:id` | Overview › Assessment & physical confirmation › Oil market assessment |
| `/energy/:section/facilities/:facility` | Data Explorer › Explore by source › Energy catalog |
| `/energy/:section/:gasSection` | Data Explorer › Explore by source › Energy catalog |
| `/energy/:section` | Data Explorer › Explore by source › Energy catalog |
| `/energy/countries/:country` | Fundamentals › Country profiles › Country profiles |
| `/energy/countries/:country/:section` | Fundamentals › Country profiles › Country profiles |
| `/eia/:slug` | Data Explorer › Explore by source › EIA |
| `/cot/:instrument/:view` | Financial Markets › Positioning (COT) › By instrument |
| `/jodi/country/:country` | Fundamentals › Country profiles › JODI country explorer |
| `/jodi/:view` | Data Explorer › Explore by source › JODI |
| `/rigs/:type` | Fundamentals › Production, OPEC+ & drilling › Rig counts |
| `/charts/gallery` | Data Explorer › Explore by source › Chart builder & gallery |
| `/markets/:market` | Data Explorer › Explore by source › Publisher market series |
| `/options-flow/:section` | Financial Markets › Options › CL options |
| `/catalysts/:id` | Market Intelligence › Events & catalysts › Catalyst tracker |
| `/settings/plugins` | Administration › Plugins |
| `/plugins/:pluginId/:pageId` | — |
| `/storage` | Administration › Storage & Recovery |
| `/settings/ai` | Administration › AI Research |
| `/settings/application` | Administration › Application |
| `/settings/appearance` | Administration › Appearance |
| `/settings/volatility-collection` | Administration › Volatility collection |
| `/settings/data-sources` | Administration › Data Sources |
| `/model/:view` | Research › Signals & features › Features |
| `/market-intelligence/:section` | Market Intelligence › Drivers, prediction markets & scenarios › Market intelligence |

## Read state and change dots

- Embedded pages keep their own path as read-tracking page (their router runs at the original URL), so their chart read state and change dots carry over unchanged.
- Panels moved off Market Pulse and Seasonality track reads on their subject page. A changed chart there shows as unread once; nothing is marked read that was not seen.
- Menu dots aggregate the same sources as the classic tabs (`config/changeSources.ts`); the test suite checks every classic source entry is shown.
