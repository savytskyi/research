# Installation and updates

Clone [Savytskyi Research](https://github.com/savytskyi/research) for a new installation. For an existing installation, see the update steps below.

## Docker Compose

Install Docker Engine 28 or newer and Compose 2.24 or newer, or a current Docker Desktop release. [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/)

From the repository root, run:

```sh
sh scripts/prepare-compose.sh
docker compose up --build --wait --wait-timeout 180
```

Open [http://localhost:5310/](http://localhost:5310/). The first start initializes local databases. Charts remain empty until you collect data. The scheduler and live crypto feed are off by default. The terminal is for one trusted operator and Compose publishes it on loopback. Keep the web service private. The application has no general user account or authorization layer.

The bind mounts persist `data/`, `state/`, `logs/`, and `reports/` on the host. For a different port, set `SR_PORT` in `.env`. Check startup with `docker compose ps`, `docker compose logs web`, or `curl -fsS http://127.0.0.1:5310/api/health`. Stop with `docker compose stop`, resume with `docker compose up --wait`, or remove the containers with `docker compose down`. The bind-mounted files persist after all three commands.

Run setup as your regular installation user on Linux or macOS. It creates the four host directories and records your numeric UID and GID as `SR_RUN_AS` in the local `.env`. It keeps an existing setting and leaves ownership and modes alone. Compose falls back to `1000:1000` when the setting is unset and requires the mount directories to exist. For a custom mount source, create it yourself and give the service account access. The numeric host-ID setup assumes standard Docker Engine without UID remapping on Linux, or Docker Desktop on macOS. With rootless Docker Engine or user namespace remapping, grant the mapped host IDs access to your mount sources.

Compose reads `.env` on the host and passes settings as environment variables. Keep the file private and edit it in the checkout. The built-in `config/` files come from the image. Rebuild after editing an included config file, or use an explicit read-only bind mount for a local config file. Give the service UID read access to any mounted configuration. Settings saved by the application persist under `state/`.

### Updating a Compose install that ran as root

Stop Compose and any other writers and back up the runtime directories and local configuration before the update. Keep an existing non-root `SR_RUN_AS` if it already has access to your data. If it explicitly selects root, replace it in `.env` with the intended numeric UID and GID. Remove any shell override so Compose uses the saved setting.

On Linux, previous starts could leave root-owned databases, lock files, backups, logs, or subdirectories. Inspect the old ownership before starting the new service:

```sh
sudo find -P data state logs reports -xdev -uid 0 -print
```

As the host administrator, grant the chosen UID:GID access to the files and directories it needs. For example, on an ordinary Linux install where these four directories exclusively contain this application's runtime files and have no nested mounts, review the list above and transfer the root-owned regular files and directories:

```sh
sudo find -P data state logs reports -xdev -uid 0 \
  \( -type f -o -type d \) -exec chown -h "$(id -u):$(id -g)" {} +
```

Run the example from the checkout as the intended host user. For custom mount sources or mixed ownership, have the administrator grant access at the actual source and preserve ownership of unrelated files. Docker Desktop installations can usually keep their existing host ownership. Then run the same setup and `docker compose up --build --wait --wait-timeout 180` commands as for a fresh installation. If startup reports a permission error, check the reported path and `docker compose logs web`.

## Native installation on Linux or macOS

Install CPython 3.13, Node.js 24 with npm and [uv 0.13.15](https://docs.astral.sh/uv/getting-started/installation/).
The lock also supports CPython 3.12. The databases are local DuckDB and SQLite files. No database server is required. Use macOS 15+ or a glibc-based Linux distribution
with glibc 2.28+ for the bundled ecCodes wheels. Both support x86-64 and ARM64.
Intel Macs build the locked `cryptography` release from source. Install the
Xcode Command Line Tools, Rust and OpenSSL 3. If you use Homebrew, set
`OPENSSL_DIR` to `$(brew --prefix openssl@3)` before syncing.
From the repository root:

```sh
uv sync --locked --no-dev --python python3.13
mkdir -p data/backups
.venv/bin/python -m backend.storage migrate
(cd frontend && npm ci && npm run build)
(cd frontend && npm run serve)
```

Open [http://localhost:5310/](http://localhost:5310/). The built Node server also serves the local API. Use Ctrl-C to stop it.

Optional standalone features use the same lock. Add `--extra ais-stream` for the
AIS stream. Pass every enabled extra on each sync.

## Open your first populated chart

After starting the terminal, run one of these commands from the repository root.
The CFTC Commitments of Traders (COT) feed needs internet access and works
without credentials. This run downloads the futures-only disaggregated report,
extracts the WTI series, and publishes the CFTC history for charts.

```sh
# Native, from the repository root
.venv/bin/python -m scripts.sync_fast --only cftc/40_sync_disaggregated.py \
  --only cftc/41_cl_nymex.py --stage energy/sync.py --scope CFTC
# Compose equivalent
docker compose exec web .venv/bin/python -m scripts.sync_fast --only cftc/40_sync_disaggregated.py \
  --only cftc/41_cl_nymex.py --stage energy/sync.py --scope CFTC
```

After the command succeeds, open or refresh
[NYMEX WTI Managed Money](http://localhost:5310/cot/wti/managed-money).
The chart shows weekly managed-money positions. If you changed `SR_PORT`,
use that port in the URL.

## Run the synthetic demo

For sample charts, use the standalone demo with Node.js 24. It runs from
bundled synthetic fixtures and requires no provider credentials, Python,
database setup, or running terminal. Follow the [local demo steps](public-demo.md#run-locally)
and open [http://127.0.0.1:5311/](http://127.0.0.1:5311/).

## Collect more data

Use `.env.example` as a reference and add credentials to `.env`, keeping any existing settings. Leave unused provider credentials blank. You can also enter credentials in Administration → Settings → Application, which take priority over `.env`. Keep this file local. [Data Sources](data-sources.md) documents provider switches, credentials and licensing. Manage collection from Administration → Settings → Data Sources. [Data collection](collectors.md) documents the `--list` and `--only` flags and the collection jobs.

Set `SR_SCHEDULER=1` in `.env` and recreate the container to enable scheduled collection under Compose. For a native install, set the same flag in `.env` and restart the Node server, or run `.venv/bin/python -m scripts.sync_scheduler` as a separate foreground process. `SR_CRYPTO_LIVE=1` enables the separate live crypto feed after a web restart. Scheduled IBKR jobs require `IBKR_HOST`, even for local TWS. Run one scheduler per data directory. With a scheduler active, use Administration → Data Sources to see freshness and queue supported sources. The scheduler evaluates the full configured source registry and may start multiple backfills, so use targeted commands if you want to collect selectively.

For Python commands launched outside the checkout, use the absolute path to the
virtualenv created above. On native installations, the existing `data/`, `state/`,
`logs/` and `reports/` paths can point to separate volumes. Standalone Python
processes also accept `SR_RUNTIME_ROOT` pointing to an absolute directory containing
their configuration, credentials and runtime files. Keep the same runtime and
storage paths across services that share a datastore.

## Storage and updates

Allow at least 4 CPU cores, 8 GB of RAM, and 20 GB of free SSD space as a starting point for the app and selective collection. Size full-history imports, market-depth archives, DuckDB spill, and backup space for your own workload. High-frequency recordings can grow far beyond the initial allowance. DuckDB's default aggregate connection memory budget is 2 GB. Python, Node, import buffers, and the OS need additional memory.

Databases default to `data/db/`. For a native external volume, export `SR_STORAGE_DIR` and initialize the directory with `.venv/bin/python -m backend.storage init --dir "$SR_STORAGE_DIR"`. Add `--allow-internal-disk` if you intentionally chose a directory on the system disk. Run native commands from the documented checkout and export the same storage settings for the web process and collectors. With Compose, keep the container paths and change the host side of the volume mount to place data on another drive. See [storage configuration](storage.md#directories) for database, archive, and backup overrides. Administration → Settings → Storage & Recovery shows resolved paths, file sizes, free space and backups. To bring an existing installation or disk to this computer, follow [recovery](disaster-recovery.md).

Before updating, record the installed Git revision and stop the scheduler, web service and any standalone collectors. Wait for in-flight native collection to finish. Back up the runtime directories and local configuration to another disk. Then switch to the new revision:

- **Compose** — run `sh scripts/prepare-compose.sh` and `docker compose up --build --wait --wait-timeout 180`. If this installation ran as root, follow the Compose upgrade instructions above first. Startup applies pending migrations and verifies a database backup before upgrading existing stores.
- **Native** — run the locked sync command above with your enabled extras, run `.venv/bin/python -m backend.storage migrate`, then run `npm ci` and `npm run build` in `frontend/`. Start the Node server and check health.

Before rolling back across a schema change, restore the matching pre-upgrade data into a separate directory and verify it. See [storage and backups](storage.md#updates-and-restore) for the backup, verification and restore commands.

When serving the application to remote users, set `VITE_SOURCE_URL` to the corresponding source for the deployed version before building. Keep access to the terminal behind an authenticated private proxy. See [the trust boundary](architecture.md#deployment-and-trust-boundary).

## Update Python dependencies

Direct requirements live in `pyproject.toml`. From a development worktree, edit
that file and run `uv lock`, or run `uv lock --upgrade-package NAME` to update
one package within its allowed range. Review and commit `uv.lock` with the
manifest. Sync a fresh environment and run the [offline checks](testing.md).
DuckDB and PyArrow upgrades need storage compatibility verification.

For pip-based packaging tools on platforms with prebuilt dependency wheels,
export the runtime dependencies from the same lock. Install the resulting
hash-checked requirements before installing the application wheel. On Intel
macOS, use `uv sync --locked --no-dev --no-editable` so the source build uses
the build constraints in `pyproject.toml`.

```sh
uv export --locked --no-dev --no-emit-project --output-file /tmp/sr-runtime.txt
python -m pip install --only-binary=:all: --require-hashes -r /tmp/sr-runtime.txt
uv build --wheel --out-dir /tmp/sr-wheels
python -m pip install --no-deps /tmp/sr-wheels/savytskyi_research-*.whl
```
