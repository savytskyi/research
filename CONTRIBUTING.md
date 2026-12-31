# Contributing to Savytskyi Research

Use a fresh checkout or a separate worktree with its own virtual environment, frontend dependencies and data directories. Use the [native prerequisites](docs/installation.md#native-installation-on-linux-or-macos), including Python 3.13, Node.js 24 and uv 0.13.15.

```sh
uv sync --locked --python python3.13
. .venv/bin/activate
(cd frontend && npm ci)
```

For local UI work, run `mkdir -p data/backups` and `python -m backend.storage migrate` from the repository root, then run `npm run dev` from `frontend/`. Open [http://127.0.0.1:5310/](http://127.0.0.1:5310/). Keep scheduling and live streams disabled unless the task calls for them. The [synthetic chart demo](docs/public-demo.md) needs only Node.

Use the [sibling Charts override](docs/charts-extraction.md#local-development) to develop generic chart changes with HMR. Production builds use the exact published package.

Run the checks for the area you changed. For example:

```sh
pytest tests/test_equity_research.py
(cd frontend && npm run test:file -- tests/demo.test.ts)
```

For broader changes, run `pytest -n auto`, `npm test`, or both. See the [testing guide](docs/testing.md) for test selection, offline isolation, and build checks.

- **Bug reports** should include the affected revision, platform, expected and actual behavior, and steps to reproduce with empty storage or synthetic inputs.
- **Pull requests** should explain the change, list checks run, and call out any provider, configuration, migration, or historical-calculation changes.
- **Collector changes** should document the source, access requirements, units, timestamps and revision semantics. Prefer an invented fixture that reproduces the relevant input shape. [Adding a source](docs/collectors.md#adding-a-source)
- **New research pages** plug into a desk registry. [Adding a research page](frontend/src/sections/README.md#adding-a-research-page)
- **Research changes** should state assumptions about missing observations, time alignment, and availability at the analysis cutoff. [Financial conventions](docs/financial-conventions.md)

Keep keys, broker details, raw provider responses, local paths and captured market data out of reports and patches. Use the [security policy](SECURITY.md) for vulnerabilities.

## Contribution licensing

Savytskyi Research is licensed under [AGPL-3.0-only](LICENSE) and stays that way. You keep the ownership of your contribution. In addition, you license your own original contribution under Apache-2.0. This lets MOVA.IO d.o.o. and everybody else reuse it, also in commercial and proprietary products. The full text is in the [MOVA.IO Contribution Terms v1.0](CONTRIBUTION_TERMS.md).

- Before a merge, everybody who wrote a part of the pull request [accepts the terms](CONTRIBUTION_TERMS.md#accept-the-terms) in a comment that names the final commit SHA. Later changes need a new acceptance.
- A ticked checkbox or a `Signed-off-by` line (DCO) is not enough.
- Name all third-party material with its source, license and required notices. It is evaluated separately.

There is no other agreement to sign, and no copyright is transferred.
