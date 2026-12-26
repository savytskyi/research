# Charts integration

Research consumes the exact `@savytskyi/charts` version in the frontend
lockfile. The separate Charts checkout owns the Rust core, generated
WASM, Canvas controllers, React views, generic dataset resolution,
synchronization, chart CSS, and prepared Market Depth rendering.

Research owns chart dataset endpoints and registration, source availability
and quality statements, the chart builder and application gallery, plugin
hosting, and the historical-liquidity endpoint and navigation adapter.
The depth backend prepares and combines tiles and reconstructs books.
Exact-session replay, liquidity analytics, and wall signals stay in the
application. Both the legacy intensity-byte feed and the prepared numeric
feed use the shared Charts raster renderer. The application supplies the
frame, cache policy, and historical and live overlay data.

## Local development

Install the exact published `@savytskyi/charts` version from the lockfile
with `npm ci` in `frontend/`. Production resolves the registry tarball
and checks its integrity from the lockfile.

For generic chart fixes, place the Charts checkout beside the application
checkout and run Vite from the application's `frontend/` directory.

```sh
npm ci
SR_SCHEDULER=0 SR_CRYPTO_LIVE=0 LOCAL_CHARTS_PATH=../../charts npm run dev
```

The path is relative to `frontend/` and can also be set in
`frontend/.env.local`. Vite resolves the existing package imports to the
sibling source, watches it for HMR, and deduplicates React and React DOM.
TypeScript uses installed declarations. Production builds use the locked
npm package and work without the sibling checkout.

Implement generic charting in [Savytskyi Charts](https://github.com/savytskyi/charts).
Applications own data collection, domain adapters, session replay, book
reconstruction, and proprietary analytics. Keep chart engine and WASM copies
out of application and plugin source. CI checks the source archive and requires
one Charts WASM module in the production and demo builds.
