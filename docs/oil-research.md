# Oil-market research methods

## South American crude

The [exports adapter](../frontend/server/trade/southAmericaCrude.ts) combines JODI crude exports (`CRUDEOIL / TOTEXPSB`) and customs data (HS 270900). Totals cover all transport modes. The panel groups countries using UN M49 South America and shows coverage alongside the series. Customs monthly values can be lumpier than JODI. [UN M49](https://unstats.un.org/unsd/methodology/m49/)

The [production and exports comparison](../frontend/server/trade/southAmericaProductionExports.ts) aligns monthly crude production and exports for Brazil, Guyana and Venezuela. It reuses the exports adapter and selects one production definition per country and month. Compare the plotted coverage and source labels before interpreting the difference.

## Inventories

[Inventory Intelligence](../backend/analytics/inventory_intel/) computes seasonal averages, percentile ranks and bands from prior years of each series using the same scope. Weekly EIA, monthly national reports, and JODI country baskets differ in coverage and publication lags. A country's observed stocks, a regional proxy, and the change implied by a supply-demand balance represent different measurements.

## Supply, demand and pricing

[Supply & Demand Intelligence](../backend/analytics/supply_demand/) uses one archived EIA Short-Term Energy Outlook release at a time for the global balance. Check the release date and the observation or forecast period when comparing editions. World supply less consumption is an implied stock change.

Brent listed futures describe the futures term structure. Weekly physical-market CFDs measure Dated Brent against forward cash Brent. Comparing those curves requires licensed CFD observations.
