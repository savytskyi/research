# Asset-class sections

The application shell (`components/NavShell.tsx`) has three levels of navigation:

| Level | What | Defined in |
|---|---|---|
| Primary | Commodities, Equities, Macro, Crypto, Options, Market Depth, AI Research | [`sections/registry.ts`](registry.ts) (`sections`) |
| Secondary | A market selector for desks with several markets, area tabs for markets with several areas, and a side menu for the current area's entries | `sections/<section>/`, with legacy Oil areas in [`config/navigation.ts`](../config/navigation.ts) |
| Global | Search, Data Explorer, Administration | [`NavShell.tsx`](../components/NavShell.tsx) (search) and the `utility` areas in [`config/navigation.ts`](../config/navigation.ts) (`globalTools` in the registry) |

Report URLs embedded in subject pages redirect to those pages. Standalone pages keep their URLs. The navigation
tests use the historic menu inventory to verify where those URLs open.

## The contract (`sections/types.ts`)

```ts
type AssetSection = {
  id: string; label: string; home: string; summary: string
  landing?: ReactNode           // custom section landing when no area uses home as its base
  marketLabel?: string         // selector label ("Commodity"); only shown with several markets
  markets: Market[]            // only markets with implemented pages
  routes?: SectionRoute[]      // { path, element }: pages the section adds
  needsOilCatalog?: boolean    // whether the section reads the legacy Oil catalog
  related?: { label; to; description }[]   // existing pages elsewhere, listed on the landing page
}
type Market = { id: string; label: string; home: string; summary: string; areas: NavArea[] }
```

`NavArea` is the navigation model of `config/navigation.ts`: areas › sections › entries, where an entry is a
standalone page (`page(...)`) or a subject page (`subject(...)`) made of blocks that embed routes (`route(...)` with
`tab(...)`s) or panels. Use the builders exported there (`tab`, `route`, `page`, `subject`, `under`, `panel`).

### Choosing a structure

The shell does not impose commodity concepts. Pick the shape that fits the asset class:

| Markets | What the shell shows | Example |
|---|---|---|
| none | The section landing ("No … data is collected yet") and `related` links | A section without implemented markets |
| one | Area tabs appear when the market has several areas. The landing can be custom, list the areas, or open the area whose `base` equals the section `home` | Macro: Macroeconomics (`/macro`), Fixed income (`/macro/fixed-income`), Foreign exchange (`/macro/fx`) |
| several | A selector (`marketLabel`), with area tabs when the selected market has several areas | Commodities (`Commodity` selector) and Crypto (`Asset` selector) |

`tests/sections.test.ts` builds a Macro-shaped section (one market, an area at the section home, a second area,
a standalone page and embedded routes) and checks how the shell locates, redirects and searches it.

### Paths

- Everything a section adds lives at or under its `home` (`/macro`, `/macro/...`). `tests/sections.test.ts` enforces
  it; only Commodities › Oil keeps its existing URLs.
- An area sets `base`. The shell mounts the area landing at `base` and each subject page at `base/<subject id>`; no
  route code is needed for them.
- A page that is a new route goes in `routes`, under the section home, and is listed in an area as a `page(...)` entry
  or embedded in a subject page with `route(...)`. Lazy-load its component (`lazy(() => import(...))`).
- An embedded route's own URL redirects to its subject page (`?at=` keeps the exact view), as Oil's do.
- A block that shows a route another section or market owns sets `secondary: true`. The route keeps opening in its
  primary home. Every route has exactly one primary home (`tests/sections.test.ts`).
- Area ids are unique across all sections: prefix them (`macro-rates`, `crypto-btc`).

### Change dots

Declare each page's `config/data_sources.json` source ids on the entry: `page(..., { sources: ['us_macro'] })` or
`tab(label, path, { sources: [...] })`. Do not add section pages to `config/changeSources.ts`; that map is for the
existing dashboard's routes.

## Adding a research page

Work on a branch in your own checkout ([Contributing](../../../CONTRIBUTING.md)).

1. Navigation: edit only `frontend/src/sections/<your section>/`: `markets` (and `marketLabel` if there are
   several), `routes` and `related`. Remove `related` links your own pages replace.
2. Pages: put components in your section folder (`sections/<section>/...`) and build them from the existing
   components (`Panel`, `PageHeader`, the chart components, `Freshness`, `DataFreshness`). Do not import from another
   section's folder or from `sections/registry.ts` (`tests/sections.test.ts` checks).
3. Server data lives in the relevant domain module under `frontend/server/`. Register the endpoint in the existing
   group under [`server/routes/`](../../server/routes/), such as `markets.ts` for market APIs or `research.ts`
   for research APIs. Use a `Route` entry for the path or prefix, methods and response policy, then pass the
   request parameters and abort signal to the domain handler. If the group already delegates the section's
   prefix to a domain handler, extend that handler. [`createLocalApi`](../../server/localApi.ts) assembles the
   groups for development, preview and the standalone server.
4. Collectors, `config/data_sources.json` entries and storage follow [Adding a source](../../../docs/collectors.md#adding-a-source)
   and the [testing guide](../../../docs/testing.md). The registry file is shared: add entries, do not reorder or reformat others.
5. Show only implemented functionality: no placeholder pages, no sample or fabricated data.
6. Tests: add yours as `frontend/tests/<section>*.test.ts`. `tests/sections.test.ts` and
   `tests/navigation.test.ts` cover desk registration, route placement and shared navigation rules. Run `npm test`,
   `npm run typecheck`, `npm run lint` and `npm run build`. The tests use Node's own runner, not Vitest.
7. If `tests/navigation.test.ts` reports the before/after inventory out of date, regenerate it with
   `node --experimental-strip-types scripts/navInventory.ts --write`. On a merge conflict in
   `frontend/tests/fixtures/navigation-inventory.md`, regenerate the file instead of hand-merging.
8. A new page should not need changes to `components/NavShell.tsx`, `sections/types.ts`, `sections/registry.ts`, `routes.tsx`, `App.tsx`,
   `config/navigation.ts`, `config/legacyNavigation.ts` or `config/changeSources.ts`. If the contract lacks
   something, change the shell in a separate pull request.

### Working example: Equities volatility

- The [Equities desk](equities/index.ts) lists Volatility in its Research area and lazy-loads
  [`Volatility.tsx`](equities/Volatility.tsx) at `/equities/volatility`. The page calls
  [`loadVolatility`](equities/marketData.ts), which builds the base-aware `/api/equities/volatility` request.
- [`marketRoutes`](../../server/routes/markets.ts) registers the `/api/equities/` prefix and delegates to
  [`equitiesResponse`](../../server/markets/equities.ts). The handler validates the method and query, reads
  the published volatility projection when available, and uses the equities Python API otherwise.
- [`tests/equities.test.ts`](../../tests/equities.test.ts) uses a temporary projection to verify the default
  response, selected history and lookback parameters. From `frontend/`, run
  `npm run test:file -- tests/equities.test.ts`.

## Shared rules

- Watchlists is under Equities › Research. QuantLab is under Commodities › Oil › Research › Price, seasonal & event studies.
  Settings is a group within Administration.
- Data Explorer includes source views from multiple desks. Administration includes cross-desk collection and settings.
  Additions to either utility area go through the shell owner.
