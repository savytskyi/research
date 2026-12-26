# Listed oil futures calendars

The contract dashboard uses NYMEX energy settlement dates for CL, MCL, HO, RB
and BZ, and ICE Futures Europe oil settlement dates for Brent and Low Sulphur
Gasoil. NYMEX BZ trades on Globex even though its expiry cash settlement references
the ICE Brent Index. The ICE index is published on the trading day after the
contract's last trading day. The dashboard uses retained daily settlements and
the provider's contract expiry and observation timestamps. Scheduled pricing
windows alone cannot establish point-in-time availability. [NYMEX WTI contract specifications](https://www.cmegroup.com/markets/energy/crude-oil/light-sweet-crude/specs) · [NYMEX BZ contract specifications](https://www.cmegroup.com/markets/energy/crude-oil/brent-crude-oil-last-day/specs) · [ICE Brent specifications](https://www.ice.com/products/219/Brent-Crude-Oil-Futures) · [ICE Gasoil specifications](https://www.ice.com/products/34361119/Low-Sulphur-Gasoil-Futures-G/specs)

| Example | NYMEX energy | ICE Brent and Gasoil |
| --- | --- | --- |
| January 19 and November 26, 2026 | No new settlement | Both settle. Brent settles at 18:00 London. ICE oil closes early on Thanksgiving. |
| April 3, 2026, Good Friday | No new energy settlement. CME carries forward April 2. | Closed |
| November 27, 2026 | Normal energy settlement time | Both settle and trading ends at 20:00 London. |
| December 24, 2026 | Energy settlement at 13:30 New York | Brent settles at 18:30 London and Gasoil at 12:30 London. Both close at 19:00 London. |
| December 28, 2026, observed Boxing Day | Settlement session | Both settle at normal times. |
| December 24, 2027, observed U.S. Christmas | No new settlement | Both are scheduled to settle at 12:30 London. |

[CME settlement notices](https://www.cmegroup.com/trading-hours#settlement) · [ICE Futures Europe oil schedule](https://www.ice.com/publicdocs/Trading_Schedule.pdf) · [ICE Christmas and New Year hours 2026](https://www.ice.com/publicdocs/futures/IFEu_Christmas_New_Year_Trading_Hours_2026.pdf)

The regular NYMEX energy session opens in the New York evening for the following
trade date and has a 17:00–18:00 ET break. Its regular pricing window ends at
14:30 ET. ICE's regular Brent and Gasoil hours are 01:00–23:00 London with a
Sunday evening open for Monday. The regular ICE pricing window ends at 19:30
London for Brent and 16:30 London for Gasoil. During the U.S./UK daylight-saving
mismatch ICE advances Brent's London settlement by one hour and preserves
Gasoil's London settlement time. A shortened session still counts when it has a
new daily settlement. [NYMEX daily settlement procedure](https://www.cmegroup.com/trading/energy/files/NYMEX_Energy_Futures_Daily_Settlement_Procedure.pdf) · [ICE temporary trading times](https://www.ice.com/publicdocs/futures/Trading_Schedule_Temporary_Trading_Hours_for_DST.pdf)

RV20 requires positive prices for the same dated contract on all 21 expected
settlement dates through its reported as-of session. Outright and spread changes
target the exact scheduled settlement date for the selected horizon. For a spread
across exchanges the target is a date on which both venues settle. Missing
observations leave the calculation unavailable. Calendar-day windows for
historical percentiles and calendar-day expiry intervals for annualized roll yield
retain their original units.

## Coverage and audit boundaries

- ICE Brent and Gasoil settlement dates cover 2025–2027. The source documents
  are the November 2025 and December 2026 oil trading schedules and the published
  year-end notices. ICE retains a rolling schedule at the same URL. Update this
  coverage as new schedules or amendments arrive. ICE settlement-session
  calculations stop at a coverage boundary and a settlement without a supported
  freshness deadline is marked stale. [November 2025 schedule reference](https://www.ice.com/publicdocs/Trading_Schedule.pdf?stock=Gold) · [ICE Christmas and New Year hours 2025](https://www.ice.com/publicdocs/futures/IFEu_Christmas_New_Year_Trading_Hours_2025.pdf)
- The installed `exchange-calendars` package maps `ICE` to its ICE Futures U.S.
  calendar. The product-specific ICE Futures Europe schedule here uses the
  exchange's own dates. The NYMEX settlement calendar remains rule-based,
  with the verified 2025 and 2026 Christmas Eve pricing-window exceptions.
  Exceptional historic NYMEX closures and early pricing windows require
  date-specific notices.
- ICE or mixed-venue live exports use quote-age freshness. The CME close/reopen
  grace period is restricted to NYMEX oil snapshots. ICE live quote grace
  requires a historical session-hours source with the product's holiday opens
  and closes, DST revisions, and contract-expiry exceptions.
- The forward curve and CL continuous series use NYMEX products, and the EIA
  archival price and chart series use NYMEX energy reference dates. The IBKR
  daily-bar collector also uses its NYMEX schedule to plan requests for optional
  products, including ICE €STR and SONIA, and its coverage checks for those
  products inherit the same schedule. Those diagnostics need separate rate and
  other commodity schedules. The implied rate calculation reads provider-dated
  bars and contract reference periods directly.

## Instrument specifications

Register listed futures and reviewed option series in [the instrument registry](../backend/markets/instrument_specs.json). Futures entries use the platform's product roots. They define the exchange, currency, multiplier, price quotation, standard outright tick, session calendar and any supported option series. Tick sizes use the instrument's quote unit. The actual contract or market rule supplies a tick when the increment depends on delivery, venue or premium.

For example, CBOT corn futures trade in cents per bushel with a 0.25-cent tick. Its monthly options have a 0.125-cent tick. The 5,000-bushel multiplier and the magnifier of 100 give $50 per quoted cent, so a futures tick is $12.50. The options analytics prefer the magnifier captured in IBKR contract details and use the registered value for older rows where it is missing. [CME Corn futures](https://www.cmegroup.com/markets/agriculture/grains/corn/specs) and [CME Corn options](https://www.cmegroup.com/markets/agriculture/grains/corn/specs/options).

The [IBKR adapter](../backend/markets/ibkr_specs.py) resolves broker symbols such as `SOFR3` for `SR3`. The [option collection config](../config/option_collection.json) identifies reviewed listings and binds IBKR classes and Saxo IDs to them. Collection schedules, scan eligibility, contract depth and price-feed entitlements are operational policies. Add the product to the appropriate policy when enabling a feature.

Dated contract records supply delivery month, exact underlying identifier, expiry date, actual last-trade time, adjusted deliverables and broker market rules. Keep this evidence with each contract. The registry supplies the verified regular option last-trade cutoff for a listed date. [Expiration rules](option-expirations.md) and [settlement calendars](futures-calendars.md) handle dated exceptions. A static specification does not establish when a historical quote or listing became available.
