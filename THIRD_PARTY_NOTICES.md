# Third-party notices

The [GNU AGPL-3.0-only](LICENSE) license covers the original Savytskyi Research
software. Copyright (C) 2026 Kyrylo Savytskyi. The following materials carry
their own terms.

| Material | Attribution and terms |
| --- | --- |
| Noto Sans Latin WOFF2 | Copyright 2022 The Noto Project Authors. Regular Latin subset of [Google Fonts Noto Sans at 2984c575](https://github.com/google/fonts/tree/2984c575fdce412ee02b2baaba67672b9a9434d8/ofl/notosans). Preserve the [SIL Open Font License 1.1 and copyright text](frontend/src/assets/fonts/OFL.txt). The browser build copies it to `licenses/NotoSans-OFL.txt`. |
| Inter Variable WOFF2 | [Inter 4.1](https://github.com/rsms/inter/tree/v4.1). Preserve the [SIL Open Font License 1.1 and copyright text](frontend/src/assets/fonts/Inter-OFL.txt). The browser build copies it to `licenses/Inter-OFL.txt`. |
| IBM Plex Mono WOFF2 | Regular and Semibold from [@ibm/plex-mono 2.5.0](https://www.npmjs.com/package/@ibm/plex-mono/v/2.5.0). Preserve the [SIL Open Font License 1.1 and copyright text](frontend/src/assets/fonts/IBMPlexMono-OFL.txt). The browser build copies it to `licenses/IBMPlexMono-OFL.txt`. |
| Natural Earth 1:50m land | Made with Natural Earth. Simplified public-domain polygons. The [map attribution](frontend/public/maps/nga-land-attribution.json) records the source, original hash and transformation. [Natural Earth terms](https://www.naturalearthdata.com/about/terms-of-use/) |
| Unicode CLDR | Turkish territory names adapted from Unicode CLDR for the EPDK lookup. Preserve the [Unicode License v3 and copyright notice](config/CLDR-LICENSE.txt). |
| Unicode CLDR 48 | Country codes and containment from [supplementalData.xml](https://github.com/unicode-org/cldr/blob/release-48/common/supplemental/supplementalData.xml) and labels from [en.xml](https://github.com/unicode-org/cldr/blob/release-48/common/main/en.xml). Unicode credits UN geography for containment. The project selects territories, keeps stable display names and aliases, groups Latin America and Sub-Saharan Africa and treats Antarctica separately. Keep the [release-48 Unicode License v3](config/licenses/CLDR-48.txt). |
| European Union, Eurostat, U.S. Census Bureau and USITC | The petroleum classification mappings select and regroup parts of the EU Combined Nomenclature and U.S. Schedule B, with selected [USITC tariff lines](https://hts.usitc.gov/) under [19 USC 1202](https://www.govinfo.gov/content/pkg/USCODE-2024-title19/html/USCODE-2024-title19-chap4-subtitleI-sec1202.htm). These are project selections and modifications. Eurostat bears no responsibility for them. Preserve source URLs and vintage labels. [Eurostat reuse terms](https://ec.europa.eu/eurostat/help/copyright-notice) · [European Commission reuse terms](https://commission.europa.eu/legal-notice_en) · [Census public-use statement](https://www.census.gov/about/policies/citation.html) |
| U.S. Energy Information Administration | STEO edition dates, correction dates, and evidence links transcribed from the [STEO archive and EIA notices](https://www.eia.gov/outlooks/steo/outlook.php). The gas-weather configuration derives heating and power weights from EIA's [2024 SEDS Table F32](https://www.eia.gov/state/seds/sep_fuel/html/fuel_use_ng.html). The source metadata and estimates used here are EIA public-domain material. [EIA reuse terms](https://www.eia.gov/about/copyrights_reuse.php) |
| NOAA National Centers for Environmental Information | The gas-weather configuration uses factual station identifiers and names from the [GHCN-Daily station inventory](https://www.ncei.noaa.gov/pub/data/ghcn/daily/ghcnd-stations.txt). The project selects the stations and assigns demand locations. [NOAA data reuse](https://www.noaa.gov/office-education/outreach-communication/faq) |
| U.S. Commodity Futures Trading Commission | Bank Participation Report dates transcribed from the [CFTC release schedule](https://www.cftc.gov/MarketReports/BankParticipationReports/ReleaseSchedule/index.htm). The schedule is CFTC public-domain material. [CFTC web policy](https://www.cftc.gov/WebPolicy/index.htm) |
| Macro publisher bindings | Application-selected series keys and legacy FRED identifiers. Observation access and reuse are governed by the [ECB](https://www.ecb.europa.eu/services/using-our-site/disclaimer/html/index.en.html), [BIS](https://data.bis.org/help/legal), [OECD](https://www.oecd.org/en/about/terms-conditions.html), [IMF](https://www.imf.org/en/about/copyright-and-terms) and [FRED](https://fred.stlouisfed.org/legal/terms/) terms and applicable series notices. |
| Savytskyi Charts | Charts come from the separately maintained [@savytskyi/charts](https://github.com/savytskyi/charts) package under the MIT License. Copyright (c) 2026 Kyrylo Savytskyi. The browser build copies its license and notices to `licenses/chart-wasm/`. |
| Rust and wasm-bindgen | Preserve the WASM dependency and toolchain notices in the pinned Charts package for the Rust 1.100.0 standard library, wasm-bindgen, wasm-bindgen-shared, cfg-if and unicode-ident. The browser build copies them to `licenses/chart-wasm/`. [Charts integration](docs/charts-extraction.md) |
| Browser npm dependencies | Preserve `licenses/npm.md` together with `licenses/Vite.txt` for the injected preload helper. |
| xlrd | Read by the STEO collector. Its license includes a notice for earlier work. This product includes software developed by David Giffin <david@giffin.org>. |
| Native code in Python wheels | [Notices](config/licenses/python-native.txt) for components bundled in the pyproj, DuckDB, cryptography, pydantic_core, rpds-py and jiter wheels. The container image includes them. |

The source archive carries dependency declarations and lockfiles. The packaged
browser assets also carry the project license and these notices. The generated
[dependency inventory](docs/dependency-inventory.md) lists each package and its
license. Retain the
applicable package-level licenses and copyright notices in any separately
distributed Python or Node environment. [Binary distribution](docs/data-distribution.md#binary-distribution)

Financial data is governed by each provider’s terms. Operators obtain their own
data access and permissions. [Provider setup and terms](docs/data-sources.md)
