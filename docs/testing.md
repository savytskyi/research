# Testing

The default suite selects unit tests. Integration, end-to-end and live checks use explicit markers.

## Setup

Install Python 3.13, Node.js 24 and [uv 0.13.15](https://docs.astral.sh/uv/getting-started/installation/). Follow the [native prerequisites](installation.md#native-installation-on-linux-or-macos)
on Intel macOS. From a fresh clone or extracted source archive:

```sh
uv sync --locked --python python3.13
. .venv/bin/activate
(cd frontend && npm ci)
```

The frontend tests find the Python environment at `.venv` in the repository root.
In a private development worktree, use the repository's `scripts.maintenance.dev_venv` bootstrap or create a fresh virtual environment as shown above.

## Categories

| Marker | What | Default run |
|---|---|---|
| `unit` | pure logic: calculations, parsing, transformations, business rules | **yes** |
| `integration` | DuckDB/SQLite files, storage concurrency/durability, repositories, collectors against fakes, API handlers, subprocesses | no |
| `e2e` | complete synchronization and application workflows (sync tiers, scheduler, launcher) | no |
| `live` | upstream service checks and private installation validations, gated by `SR_TEST_LIVE=1` | never automatic |

A test's category comes from `tests/categories.py` (per file, with per-class/per-test overrides) unless the test
carries an explicit marker. Unlisted tests are `unit`. When you add a test that opens database files, starts a process
or runs a whole tier, add it to `tests/categories.py` (or mark it).

## Commands

```bash
pytest -n auto                           # unit suite (default selection)
pytest -m integration -n auto            # integration
pytest -m e2e -n auto                    # end-to-end workflows
SR_TEST_LIVE=1 pytest -m live tests/test_live_providers.py  # opt-in EIA archive check
pytest -m "not live" -n auto             # all offline tests (CI, releases)
pytest -m "not live" tests/test_gie.py   # all offline tests in one module
pytest -m "not live" tests/test_gie.py::GieTests::test_interrupted_full_resumes_next_window  # one test
pytest -m "not live" -k options          # a feature across modules
pytest --lf                              # re-run only the last failures
```

Run the frontend suite from `frontend/` with the Node test runner through these package scripts.

```bash
npm test                                 # all frontend tests (node --test, guarded by tests/setup.ts)
npm run test:fast                        # without the two end-to-end Python analytics tests
npm run test:file -- tests/gie.test.ts   # focused
npm run lint
npm run typecheck
npm run build
```

Run the browser integration suite from `frontend/`. It verifies request cancellation, research page state and mobile layouts at 320 px and 390 px with fixture responses.

```bash
npx playwright install --only-shell chromium
npm run build
npm run test:browser
```

On Linux, add `--with-deps` to install Chromium's system libraries. Use `npm run test:mobile` to run only the mobile suite.

Run the Python checks from the repository root.

```sh
ruff check .
ruff format --check .
uv build --wheel --out-dir /tmp/sr-wheels
(cd frontend && npm run build && npm run build:demo)
python -m scripts.maintenance.check_distribution --build frontend/dist
python -m scripts.maintenance.check_distribution --demo frontend/dist-demo
```

CI extracts `git archive HEAD^{tree}` into a fresh directory, installs dependencies there, then runs the offline Python and Node suites, ESLint, TypeScript, both frontend builds and the Chromium integration suite. The frontend suite includes an HTTP smoke test that migrates temporary storage, collects and extracts synthetic CFTC archives, and verifies the COT chart response before publication and after a revision. It checks that an unmigrated database produces a server error while migrated empty storage returns `503` with `not_published: true`. CI also checks the offline captured-provider regressions in the private checkout. To verify the production image from an extracted source tree, run `docker buildx build --platform linux/amd64,linux/arm64 .` with a builder that supports both architectures.

## Provider data and installation tests

| Dependency | Shared coverage | Private regression inputs |
| --- | --- | --- |
| Publisher PDF, Excel, Word and HTML | Generated PPAC PDF, STEO, UK stocks and EPDK workbooks, EPDK Word tables, and HTML for national customs, Mysteel, BSEE and Aramco | Archived PPAC, NBS, METI, EPDK, India and Japan Customs, inventory bulletins, legacy STEO, Energy Institute workbooks, and publisher notices |
| Provider API formats and archives | Synthetic GACC, GIE, GFW, NASA FIRMS, Copernicus STAC, NGA, PortWatch, Comtrade and ENTSOG inputs | Captured Census, ENTSOG, NGA, GIE, Copernicus, PortWatch, GDACS and World Bank flare evidence, and registry comparisons |
| Credentials, broker connections, subscriptions | Fakes for authentication, responses, quotas and broker events | Entitled source captures stay in private Git. The public live check uses an unauthenticated EIA endpoint. |
| Installation-specific state and software | Temporary DuckDB/SQLite databases, fake processes and local test HTTP servers | Private Comtrade and PortWatch config, release-date audit, recovery tools, the Census rollout monitor, collected EIA, COT and Baker Hughes history, installed Hermes |

The source export omits `tests/private_regressions/` and the captured corpus in `tests/fixtures/`. The exported tests generate synthetic provider responses and documents. Maintainers can run the exact-source offline checks with `pytest -m 'not live' tests/private_regressions` in the private development worktree. The live marker covers upstream service checks and tests that read installation-specific history or depend on local software. Native copy-on-write snapshot process tests require a filesystem that supports clones. Tests for cache behavior and the locked-read fallback run on ordinary Linux filesystems.

## Reporting

Every pytest run prints the 10 slowest tests over 0.5 s, the skip/fail reasons (`-ra`) and counts by category.

```bash
pytest -m "not live" -n auto --durations=30        # slowest tests
pytest -m "not live" -n auto --junitxml=report.xml # machine-readable: per-test time, failures, skips
python tests/report.py report.xml                  # time per file, slowest files, counts, failures/skips
```

Flaky tests: a failure that does not reproduce when the test runs alone (`pytest <nodeid>`) is still a bug. Record it
in `tests/categories.py` `FLAKY` with the reason; every run then lists its outcome under *known flaky tests*. No
automatic reruns: find the cause.

## Safety: what tests can never do

`backend.common.testguard` is installed by `tests/conftest.py` (`SR_TEST_MODE=1`) before any application module is imported,
and in every Python child process (through `backend.common.obs_boot.sitecustomize` on `PYTHONPATH`); `frontend/tests/setup.ts`
does the same for frontend tests. Under a test:

- network beyond loopback is refused (providers, Telegram, any API) and IBKR TWS/Gateway ports are refused even on
  loopback;
- the production checkout's `data/`, `state/`, `logs/`, `reports/`, `.env` and the production storage directory
  (local Git storage configuration and the archive disk) cannot be read or written; nothing in the production checkout
  can be written; `duckdb.connect`/`sqlite3.connect` on those paths fail;
- real `.env` files are never loaded and credential variables are removed (use the `fake_credentials` fixture);
- `launchctl`, `hermes`, the scheduler and scripts in the production checkout cannot be started;
- the sync entry points refuse to replace the interpreter, start real jobs, contact IBKR or write outside temporary
  directories (`backend.orchestration.isolation`; tests call `scripts.sync_all.main(argv)` through `tests/sync_entry.py`, never
  `runpy` as `__main__`); every launcher (`sync_*.py`, `scripts.ibkr_sync`) refuses to replace a test interpreter.

Each refusal raises `TestModeViolation` naming the operation (network refusals are also `ConnectionRefusedError`).
Storage, locks and logs of every test process point at a private temporary directory on the local SSD. Live tests (`SR_TEST_LIVE=1`) may use the network and read
production data; every write protection stays on.

Shared fixtures (`tests/conftest.py`): `memory_duckdb`, `fake_credentials`, `notifications` (captured alerts),
`no_sleep` (records delays instead of sleeping).

## Parallel runs

Use `-n auto` to select a worker count based on available memory.
Set `SR_TEST_WORKERS` to override it. Each worker uses its own temporary
storage, locks and logs. The frontend test runner uses four workers.

## Development testing rules

1. While developing, run the focused tests for what you changed (`pytest tests/test_<module>.py -m "not live"`).
2. Before committing, run the tests of the affected module or component; add the unit suite if you touched shared code.
3. Widen (integration, all offline) only when the change touches shared infrastructure: storage, orchestration/runner,
   backend/common/, the test infrastructure, or several components.
4. The full offline suite runs in CI, before major releases, or when explicitly requested; not for every small change.
5. Never run live tests automatically.
6. Do not re-run equivalent tests without a reason; do not investigate unrelated failures unless they block verifying
   your task (note them instead). Stop when the acceptance criteria are met.
