# Listed futures roll methodology v2

The listed daily research series reads delivery month and last trade date from
qualified IBKR contract details. CL joins observations to that registry by
contract ID and keeps its consecutive monthly ranks. QuantLab's other listed
roots use the delivery order in their own listings. The roll occurs at the
close five CME settlement sessions before last trade. That session's return
uses the outgoing contract's two marks. The next session uses the incoming
contract. A missing mark leaves a gap.

The exchange calendar is evaluated back from each expiry, including dates past
the price archive's end. A shortened day with its own settlement counts once.
A holiday with no new settlement is excluded. CME's 2026 Thanksgiving notices
provide both cases, and its Good Friday notice distinguishes the energy and
metals calendar from that of interest rates.

- [CME trading and holiday hours](https://www.cmegroup.com/trading-hours)
- [Thanksgiving 2026 settlement notice](https://www.cmegroup.com/tools-information/holiday-calendar/files/2026/thanksgiving-holiday-settlement-times-2026.pdf)
- [Good Friday 2026 settlement notice](https://www.cmegroup.com/tools-information/holiday-calendar/files/2026/good-friday-holiday-settlement-times-2026.pdf)

With identical listing details, calendar rules, and overlapping marks, appending
later daily bars leaves all earlier held identities and daily returns identical.
Adding or correcting an older mark, revising a listing, or receiving an
exchange calendar correction changes an input. Record the input edition when
reproducing a study. The daily return series is distinct from full-window
statistics, which can change when more sessions become available.

## Selection by contract family

CL outright and inventory spread research use the verified listing. QuantLab's
five-session research selector covers CL, MCL, NG, GC and SI. Dated bars and
front curves use exact listed dates, and front-through-expiry series use their
own roll convention. Rates research uses contract-level prices and explicit
last trade dates.

## Derived studies and prices

- The listed leg of QuantLab conditional, strategy, event, cross-market, analog,
  and walk-forward research uses the revised method where supported. New saved
  runs record the price methodology in their input lineage and manifest.
  Existing saved runs retain their inputs and hashes.
- WTI seasonality and WTI vs XOP derive their responses on demand and expose the
  listed roll version. The CL outright validation/export writes
  `cl_ibkr_validation_v2.json` and `cl_ibkr_continuous_v2.csv`.
- Positioning Research and Inventory Hedger use study method v4. Their versioned
  outputs cover CL returns and held CL calendar spreads. The Positioning Model
  caches its corrected result as model v2. Earlier study and model files remain
  available for comparison. These studies retain their existing research
  provenance labels and requirements.
- The EIA-only ranks and return studies, spot assessments, raw listed bars,
  and individual listed-contract returns use their existing inputs and methods.


## Strict QuantLab delivery verification (methodology 10)

At each applicable New York cutoff, the selected delivery must have qualified
contract details and the immediately preceding scheduled delivery must have
qualified details with a five-session roll date on or before that session.
A switch requires the adjacent delivery and both closes on the switch session.
The return through the switch still uses the outgoing contract. An identity
received or requalified later can restore a window at a later evaluation cutoff.
It cannot restore a historical strategy session or a rolling window evaluated
before that identity was available.

CL, MCL and NG have consecutive nearby months. The COMEX GC and SI listing
cycles guarantee consecutive nearby months even when their farther listings
are seasonal. The verification uses the existing grain delivery schedules for
ZC, ZW and ZS when the dated adapter is called directly. The QuantLab study
market list is unchanged. The strict adapter reports unsupported selection
when it has no rule for a root. [CME Natural Gas futures specs](https://www.cmegroup.com/markets/energy/natural-gas/natural-gas/specs) · [CME Micro WTI original listing](https://www.cmegroup.com/market-regulation/rule-filings/2021/6/21-154.pdf) · [CME Gold and Silver listing expansion](https://www.cmegroup.com/notices/electronic-trading/2025/01/20250120.html)

Price coverage reports sessions lacking a verified contract selection and roll
sessions lacking a required close separately. The study coverage snapshot uses
its evaluation cutoff. Chronological strategies, rolling correlations and
price-derived signals use their own cutoffs. The analog curve-spread feature
has a separate front-through-expiry convention and continues to verify its own
legs. Analog outcomes and realized volatility use the five-session selector.

Regenerate prior saved strict **Events**, **Cross-market** (either leg),
**Conditional**, **Strategy** and **Analogs** studies with CL, MCL, NG, GC or SI
to use the corrected selection. This includes walk-forward validation and
Conditional or Strategy studies that use dated **Momentum** prices or the
**Gold/Silver ratio**, including those with reconstructed signals. QuantLab flags
affected prior runs as obsolete and keeps their original results. Retrospective
Events and Cross-market, reconstructed descriptive studies without dated price
inputs, and CL Options Indicators use their existing pricing methods.
