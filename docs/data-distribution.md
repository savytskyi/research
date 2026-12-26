# Data inventory and distribution

Savytskyi Research stores collected data and research locally.

| Location | Contents | Distribution |
| --- | --- | --- |
| `data/db/` or configured storage, archive, and backup directories | DuckDB and WAL files for fundamentals, trade, positioning, physical evidence, IBKR, equities, options, crypto, derived research and market depth. SQLite system state, legacy SQLite stores, journals and backup copies. | Runtime only. |
| `data/raw/`, `data/clean/`, `data/energy/` | Provider responses, SEC filings, publisher documents and extracts. Observed formats include JSON, CSV, Parquet, HTML, PDF, XLS/XLSX, ZIP, TAR and gzip streams, binary payloads, and cached page assets. | Runtime only. |
| `data/derived/`, `data/model/`, `data/asof/`, `data/events/` and research databases | Normalized history, signals, assessments, models, vintages, snapshots and chart inputs. Includes data derived from third-party observations. | Runtime only. |
| `state/`, `logs/`, `reports/`, `market_intelligence/data/` | Response and browser caches, SQLite and browser stores, JSON/JSONL, CSV, gzipped responses, Parquet, NPZ, PNG, checkpoints, request queues, receipt logs and local research inbox files. | Runtime only. |
| Depth recordings and archive roots | User-supplied depth recordings, raw event Parquet, catalog manifests, replay buffers and analytics caches. Event streams may include original record bytes. | Local provider or operator material. Keep both originals and derived replays private. |
| External data volumes, backup roots and pre-cutover generations | Historical copies, database snapshots, compressed archives, old caches and prior frontend builds. | Keep these outside build contexts and source archives. |
| Notebooks, exports and screenshots | Jupyter notebooks can carry output tables and plots. Screenshots, recordings and chart exports can display private or licensed observations even when no underlying dataset is included. | Documentation images use synthetic fixtures or explicitly reviewed publisher data collected in isolation. Keep private-installation captures outside source exports. See the [screenshot provenance](public-demo.md#terminal-screenshots). |
| `tests/fixtures/` | Private parser evidence, including captured responses and upstream PDFs, Excel/Word files, HTML, XML, ZIP files and CSVs from energy, trade and physical-data providers. The tree is excluded as a whole. | Private regression suite only. Shared fixtures use invented data under `tests/`. |
| `config/` | Application definitions, provider identifiers, classification mappings and analyst-defined regions. | The archive includes the reviewed definitions. Provider-derived inputs listed below are supplied by the operator. [Attribution](../THIRD_PARTY_NOTICES.md) |
| `frontend/public/` and `frontend/dist/` | Public assets consist of Natural Earth land geometry and its attribution. The build adds compiled code, styles, the chart renderer and locally bundled fonts with their licenses. Charts query the local API at runtime. | Build rejects extra public files. Distribute only verified builds from clean source. [Third-party notices](../THIRD_PARTY_NOTICES.md) |

Installation initializes empty schemas. Collection starts through targeted sync commands or when the operator
explicitly enables scheduled collection. Compose also leaves crypto streaming off
until enabled. Use each operator's own credentials, subscriptions, local files
and permissions. [Provider setup and rights](data-sources.md)

## Prepare a standalone source release

Maintain collectors, calculations, permission checks and tests in one application
tree. Keep credentials, authorization records, provider choices and storage
outside the export. Apply conservative defaults to new installations. Verify
existing overrides and historical-use rights before upgrading an operator.
Use a temporary candidate for pending changes, then fold approved changes back
into the shared tree. Never use a public-only patch to bypass a permission check.

### 1. Freeze and inspect the source

Use a clean scratch worktree at the approved revision with its own activated
Python environment. Review the changes since the last release, especially
provider definitions, fixtures, Markdown, screenshots, generated files and
notices. Keep private decisions and correspondence outside the payload. Check
that the intended repository will accept **Issues → New issue** reports and
assign someone to monitor licensing and attribution concerns.

Run the following sections in the same shell outside any production installation.
Use Git with support for `git archive --mtime`. Start with a new directory under a
scratch location outside the checkout. The tree form avoids a private commit ID
in the tar header. The fixed timestamp makes the export reproducible.

```sh
set -eu
test -z "$(git status --porcelain)"
revision=$(git rev-parse --verify HEAD)
stamp=$(git show -s --format=%ct "$revision")
out=$(mktemp -d)
archive="$out/research-source.tar"
python -B -m scripts.maintenance.check_distribution --archive "$revision"
git archive --format=tar --mtime="@$stamp" --output="$archive" "$revision^{tree}"
python -B -m scripts.maintenance.check_distribution --source-file "$archive"
(cd "$out" && shasum -a 256 research-source.tar > SHA256SUMS)
tar -tf "$archive" > "$out/manifest.txt"
printf 'Review %s\n' "$out/manifest.txt"
```

Review the manifest and file contents before continuing. Reject Git metadata,
secrets, private settings, provider captures, restricted fixtures, runtime data,
backups and recovery material. Confirm the software license, third-party notices,
CLDR licenses and synthetic test inputs are present. Automated checks cannot
detect every secret or copied observation embedded in otherwise valid source.
Scan the extracted source and final assets with Gitleaks using full redaction.
Review its findings and keep any scan output outside the distribution.
Fix the shared source or export rules and start again if anything fails.

### 2. Verify a fresh extraction

Keep this build separate from the directory that will become the repository.
Use isolated storage, no provider credentials and the locked dependencies.
Keep scheduled collection and live streams off. Follow [Testing](testing.md)
for tool versions, browser checks and fixture isolation.

```sh
mkdir "$out/build"
tar -xf "$archive" -C "$out/build"
(
  cd "$out/build"
  unset VIRTUAL_ENV UV_PROJECT_ENVIRONMENT
  export SR_TEST_LIVE=0 SR_SCHEDULER=0 SR_CRYPTO_LIVE=0
  uv sync --locked --python python3.13
  . .venv/bin/activate
  python -m pytest -m 'not live' -n auto
  uv build --wheel --out-dir "$out/wheels"
  (cd frontend && npm ci && npm run lint && npm test && npm run build && npm run build:demo)
  python -m scripts.maintenance.check_distribution --build frontend/dist
  python -m scripts.maintenance.check_distribution --demo frontend/dist-demo
)
```

Inspect wheel contents and notices. Test an empty installation without
production mounts or external network access. Verify zero credentials, empty
observation tables, expected provider defaults and working settings and guide
pages. Keep images, demos and other binaries separate from the source release.

Keep the reviewed archive independent of private Git history. Distribute the
license, notices and matching source with each applicable artifact.

## Bundled federal references

The exact paths below are allowlisted for source distribution and included in
the Docker context. Keep their attribution with the files.

| Path | Contents and provenance |
| --- | --- |
| `backend/collectors/steo/publication_dates.json` | Project transcription of edition dates, schedule and workbook correction evidence, with links to the EIA archive, reports and notices. This public-domain reference index contains dates and evidence links. [EIA archive](https://www.eia.gov/outlooks/steo/outlook.php) · [EIA reuse terms](https://www.eia.gov/about/copyrights_reuse.php) |
| `config/gfs_gas_weights.json` | Project station selection and regional assignments, factual NOAA/NCEI station identifiers and names, and weights computed from public-domain EIA SEDS 2024 F32 volumes. Heating sums published residential and commercial Bcf. Cooling uses electric-power Bcf. The release cutoff and method are recorded with the [gas-weather model](weather-forecasts.md). [EIA Table F32](https://www.eia.gov/state/seds/sep_fuel/html/fuel_use_ng.html) · [NOAA GHCN-Daily](https://www.ncei.noaa.gov/products/land-based-station/global-historical-climatology-network-daily) |
| `config/cftc_bank_participation.json` | Report dates paired with scheduled release dates from the public-domain CFTC Bank Participation Report calendar. [CFTC release schedule](https://www.cftc.gov/MarketReports/BankParticipationReports/ReleaseSchedule/index.htm) · [CFTC web policy](https://www.cftc.gov/WebPolicy/index.htm) |

## Other reviewed references

- `config/countries.json` comes from Unicode CLDR release-48. Run `python scripts/maintenance/build_countries.py /path/to/cldr/common` with that release to reproduce it. The generator verifies each input hash, derives alpha codes and territory membership from CLDR and applies project compatibility names. Numeric trade identifiers remain in their originating adapters and configuration.
- `config/epdk_countries.json` contains Turkish names and an input hash. Preserve both Unicode notices in [third-party notices](../THIRD_PARTY_NOTICES.md). The separate simplified Natural Earth geometry carries attribution and transformation metadata next to the map.
- `config/petroleum_trade.json` and `config/us_schedule_b.json` select tariff codes, effective dates, labels and project product groupings. [Eurostat metadata reuse](https://ec.europa.eu/eurostat/help/copyright-notice), [US statutory tariff](https://www.govinfo.gov/content/pkg/USCODE-2024-title19/html/USCODE-2024-title19-chap4-subtitleI-sec1202.htm) and [federal works](https://uscode.house.gov/us/usc/t17/s105/) cover the identified sources within their scope. No source excerpts, WCO publication, Comtrade reference downloads or trade observations ship.
- `config/equity_earnings.json` records selected dates, sessions and issuer evidence links. These are individually curated [facts](https://copyright.gov/help/faq/faq-protect.html), separate from the earnings releases and vendor calendars. Keep date precision and historical availability constraints. Legacy series definitions contain identifiers and routing metadata only.

## Deployment tooling

The source archive includes `deploy/preflight.py` and its fixture-based tests.
Run `python deploy/preflight.py HEAD` from the operator's Git checkout to check
tracked environments, applied database migrations and frontend dependencies.
The macOS Node lookup uses the project's LaunchAgent names and falls back to
`NODE` or the executable on `PATH`.

The private checkout retains the installation runbooks, service definitions,
storage and watchdog scripts, and the Census rollout monitor. The monitor
checks a particular rollout against an operator-supplied baseline, including
quota and partition assumptions. Its regression test stays with the private
suite.

## Macro publisher bindings

The distribution check allows the exact path `config/macro_publisher_series.json`.
It maps 59 selected public series across seven datasets to the application's
legacy FRED identifiers. The registry contains publisher dimension keys, display
labels, country or region, units, metric types, IMF GDP reference periods, and
project notes on edition differences. The reference periods describe the unit
basis for GDP. This selection contains no observation values, vintage records,
provider exports, credentials, personal information or installation settings.
The operator's installation stores observations separately.
| Publisher | Series selected by the application |
| --- | --- |
| ECB | Daily deposit facility rate. [ECB Data Portal](https://data.ecb.europa.eu/data/datasets/FM/FM.D.U2.EUR.4F.KR.DFR.LEV) |
| BIS | Monthly real broad effective exchange rate indices. [BIS effective exchange rates](https://data.bis.org/topics/EER) |
| OECD | Monthly long-term government bond yields, seasonally adjusted unemployment, and amplitude-adjusted composite leading indicators. [OECD Data Explorer](https://data-explorer.oecd.org/) |
| IMF | Monthly primary commodity prices and quarterly real GDP. [PCPS](https://data.imf.org/en/datasets/IMF.RES%3APCPS) · [QNEA](https://data.imf.org/Datasets/QNEA) |

Review changes to the bindings for embedded provider material before exporting. For observations and derived results, ECB and BIS require source
credit and apply reuse conditions. OECD requires attribution and may carry
third-party restrictions. IMF applies permissions to systematic downloads and
commercial reuse. FRED series can carry rights set by the underlying publisher.
[Attribution and terms](../THIRD_PARTY_NOTICES.md)

## Operator reference inputs

The application starts with empty storage. Optional collectors use the following
local inputs when configured. Obtain the upstream reference material under the
applicable provider terms and retain its attribution in the operator’s installation.

| Integration | Local input |
| --- | --- |
| NBS backfill | `config/nbs_archive.local.json` can seed rolling NBS report discovery with older verified links. For an existing installation, copy the previous index to this path before upgrading if you have no local index. Local index copies are excluded from source exports and Docker. |
| JODI release history | `config/jodi_release_calendar.json` and `config/jodi_vintage_evidence.json` can supply schedule and archive metadata. Local collection receipts also support point-in-time reconstruction. |
| ENTSOG and customs | `config/entsog.json` supplies verified points, operators and corridors. `config/bilateral_trade.json` supplies Japan Customs, Korea Customs and India TradeStat reference mappings. |
| Physical and satellite monitoring | `config/nga_infrastructure.json`, `config/gfw_zones.json`, `config/copernicus_rois.json` and `config/satellite_evidence.json` supply source-specific points, monitoring polygons and provenance. |
| OPEC and ISM | `config/opec_targets.json` supplies reviewed target transcriptions. `config/ism_calendar.json` supplies separately entitled schedule and first-release evidence. |
| USDA Crop Progress | `config/usda_unreadable_releases.json` lists historical releases verified to hold no readable observations (delay notices and the 1997 side-by-side layout) by URL and SHA-256. Each is recorded once without observations instead of failing every run. Without the file, those releases are reported as failed downloads. |
| AISStream | `config/aisstream_permissions.json` records the operator’s own access, retention and display decisions. |
| PortWatch and Comtrade | Supply the installation-specific reference files and permissions described in the [provider guide](data-sources.md). |

For Compose, bind-mount the individual files read-only at the corresponding
paths under `/app/config`. The integration code and test fixtures cover these
formats. The chart gallery generates clearly labeled synthetic inputs.

## Binary distribution

The Dockerfile builds a local installation. A separately distributed browser
build, Python wheel or container needs Corresponding Source matched to that
artifact. Configure `VITE_SOURCE_URL` to offer the deployed version’s source,
including the chart workspace, build and installation scripts, and exact
source revisions for bundled dependencies as required by their terms.
[GNU AGPLv3, sections 1, 6 and 13](https://www.gnu.org/licenses/agpl-3.0.en.html)

For a separately conveyed image, retain the binary manifests, downloaded wheel
and image digests, package notices and any required source or relinking
materials. Resolve Python wheels down to their native libraries. In particular,
certifi’s MPL files require source availability, Shapely’s GEOS libraries carry
LGPL requirements, and NumPy’s OpenBLAS build carries GCC runtime terms.
The image installs Debian's ecCodes in place of the eccodeslib and eckitlib wheels.
Those wheels bundle OpenSSL 1.1, Kerberos and LGPL libraries without notices or source.
[python-native.txt](../config/licenses/python-native.txt) holds the notices that the
pyproj, DuckDB and Rust-based wheels omit. Update it when their versions change.
xlrd's license covers "some earlier work" by David Giffin with an advertising clause.
Its file headers deny any content from him, so it is unclear whether the clause applies
to the released files. The FSF considers such clauses incompatible with the GPL. Keep
both license texts and the acknowledgement in the third-party notices.
Keep the PDFium build notices, PyArrow’s Apache NOTICE, the Node distribution
license, and Debian’s package copyright files. Include the
[pyluach 2.3.0 MIT notice](../config/licenses/pyluach-2.3.0.txt) when conveying
that wheel, which omits it. [Mozilla MPL 2.0](https://www.mozilla.org/en-US/MPL/2.0/) · [GEOS](https://libgeos.org/project/) · [PDFium bindings](https://github.com/pypdfium2-team/pypdfium2#licensing)
