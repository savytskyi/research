# Synthetic chart demo

The demo is a separate static application. The chart engine renders deterministic fixtures in the browser. The demo process has no dashboard routes, storage, collector, Python or broker dependencies. All providers are outside its scope, including providers enabled on a private installation. Collection switches alone do not control redistribution of stored data.

## Screenshots

![Synthetic candlestick and volume chart with a history navigator](images/synthetic-price-volume.webp)

![Synthetic forecast with 50% and 90% ranges alongside a synthetic options open-interest matrix](images/synthetic-forecast-options.webp)

Both screenshots were captured from the local demo with the fixtures in the chart gallery of `@savytskyi/charts`. The plotted data is invented, including the prices, dates and scenarios. Refresh these images using the standalone demo on loopback with a clean browser profile.

## Terminal screenshots

These captures show the self-hosted application. All were taken on an isolated local installation.

![WTI managed-money net positions, weekly report details and a five-year chart](images/wti-managed-money-positioning.webp)

WTI futures-only Commitments of Traders observations from the U.S. Commodity Futures Trading Commission. The selector shows the CFTC instrument identifier. [CFTC public-domain and attribution policy](https://www.cftc.gov/WebPolicy/index.htm#copyright)

![U.S. Treasury constant-maturity yields by tenor for two observation dates](images/us-treasury-yield-curve.webp)

The Federal Reserve Board's H.15 selected interest rates, shown as a comparison of two U.S. Treasury yield curves. [H.15 release](https://www.federalreserve.gov/releases/h15/) · [Federal Reserve Board reuse policy](https://www.federalreserve.gov/disclaimer.htm)

![Crypto derivatives workspace with synthetic open interest and price series](images/synthetic-crypto-open-interest.webp)

The terminal renders a synthetic 30-day example. All displayed prices, open-interest values and coverage counts are invented.

## README animation

[`research-terminal-ansi.gif`](images/research-terminal-ansi.gif) is original project artwork with invented figures, under the project license. [`readme_terminal.py`](../scripts/maintenance/readme_terminal.py) draws every frame, including the lettering, and uses FFmpeg to write the file.

## Run locally

Use Node.js 24 and run the following from the repository root. Open [http://127.0.0.1:5311/](http://127.0.0.1:5311/) after startup.

```sh
cd frontend
npm ci
npm run build:demo
npm run serve:demo
```

## Prepare a release

Use the [source distribution checks](data-distribution.md#prepare-a-standalone-source-release).
Build with `VITE_SOURCE_URL` set to the HTTPS URL for the matching public source.
Keep the license notices and verify the resulting directory from the repository root:

```sh
python -m scripts.maintenance.check_distribution --demo frontend/dist-demo
```

## Verify the deployment

- Use Node 24 and a separate unprivileged user. Deploy only `frontend/server/demo.ts` and `frontend/dist-demo/` with that directory layout, read-only. Run `node --experimental-strip-types server/demo.ts` from `frontend/`. The origin listens only on loopback port 5311. It checks the build manifest on startup and serves exact paths from memory. Verify artifact provenance separately because the manifest travels with the files.
- Give the demo its own HTTPS origin and a single upstream. Keep the private server, Vite, API routes, diagnostics, provider caches and storage mounts off that origin. Use request and connection limits at the edge. Disable request bodies and query logging. Purge old proxy and CDN objects before switching traffic.
- Check that the root and chart assets load, only same-origin static requests occur, and the source link matches the build. Verify that API reads, writes, unknown paths and backup files return empty errors, including through the public proxy. Verify HTTPS and direct listener restrictions before opening access.
