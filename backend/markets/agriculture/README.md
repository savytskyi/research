# Agricultural commodities

The Commodities section covers CBOT corn (ZC), Chicago soft red winter wheat (ZW), and soybeans (ZS). IBKR daily and
15-minute bars retain the exchange's cents-per-bushel prices. The daily continuous front series uses the exchange
delivery calendar and keeps roll gaps. It requires the preceding listed delivery contract before publishing a
verified front-contract window. Positioning reuses the CFTC futures-only and futures-and-options reports.

## USDA fundamentals

The daily `usda_agriculture` scheduler entry invokes `.venv/bin/python -m backend.markets.agriculture.sync`. Each source can also be
run independently with `--source wasde|psd|crop_progress|export_sales|quick_stats`. The archive budget controls how
many files the next run adds, newest first. Historical backfill continues on subsequent scheduled runs.

| Dataset | Coverage and vintage handling |
| --- | --- |
| [WASDE](https://www.usda.gov/historical-wasde-report-data-3) | Machine-readable reports from April 2010. The archive retains release dates and publisher corrections. Historical estimates remain attached to the marketing year and release. |
| [FAS PSD](https://fas.usda.gov/psdonline) | Country balances with history starting in 1960/61 where supplied. The bulk files provide the latest official revisions. The collector retains each changed download with its observed time. |
| [NASS Crop Progress](https://esmis.nal.usda.gov/publication/crop-progress) | U.S. selected-state totals from the original reports. The current and previous week are captured separately so revisions retain the correct publication date. Wheat distinguishes winter and spring wheat. |
| [FAS Export Sales](https://esrqs.fas.usda.gov/reports/weekly-historical-report) | Official U.S. weekly sales, shipments, outstanding sales and commitments from 1990. Wheat includes all classes and SRW separately. Split weeks across marketing year boundaries keep both published portions. The history report does not include each week's publication timestamp. |
| [NASS Quick Stats](https://www.nass.usda.gov/Quick_Stats/) | Optional U.S. national annual survey estimates for acreage, yield and production. Requires `USDA_NASS_API_KEY` in the deployment environment. |

The Export Sales collector uses the current ESRQS API directly. Its previous URL drops report parameters during
redirects. ESRQS currently omits its issuing intermediate from the TLS chain. The collector supplies the
[DigiCert intermediate](https://knowledge.digicert.com/general-information/digicert-trusted-root-authority-certificates)
with SHA-256 fingerprint `C8025F9FC65FDFC95B3CA8CC7867B9A587B5277973957917463FC813D0B625A9`
for that endpoint, with hostname verification and a full chain to a trusted root. Remove the workaround once the
publisher serves the complete chain.

First-seen receipt timestamps are kept separate from publication dates. Changed source payloads are retained under
`data/raw/agriculture/snapshots`. Parsed observations and release history are in the `agriculture` schema of
`fundamentals.duckdb`.

Stocks-to-use is ending stocks divided by domestic use for the world and ending stocks divided by total use
(domestic use plus exports) for each country. The dashboard keeps U.S. WASDE figures in the report's domestic
units and displays PSD figures in PSD's metric units. Monthly benchmark and seasonal charts reuse the World Bank
Pink Sheet and IMF via FRED collectors.
