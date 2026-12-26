import { hasTradeData } from '../lib/trade'
import { sectionMatches as matches, hasNumericData } from '../lib/research'
import { GulfDisruptions } from '../components/GulfDisruptions'
import { OfficialProduction } from '../components/OfficialProduction'
import { AsianOil } from '../components/AsianOil'
import { RegionalInventories } from '../components/RegionalInventories'
import { DetailedPetroleumTrade } from '../components/DetailedPetroleumTrade'
import { EiaInternational } from '../components/EiaInternational'
import { EiaPetroleum } from '../components/EiaPetroleum'
import { CountryOverview, CountryBalance, GlobalOverview, SourceHealth } from '../components/EnergyResearch'
import { EnergyDrilling } from '../components/EnergyDrilling'
import { EnergyWeather } from '../components/EnergyWeather'
import { EnergyAviation } from '../components/EnergyAviation'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, NavLink, useParams, useSearchParams } from 'react-router-dom'
import { energyApi, energySections, countrySections, sectionSlug, existingViews } from '../lib/energy'
import { isGie } from '../lib/gie'
import type { EnergyCatalog, EnergySeries } from '../../shared/types/energy'
import { useApi } from '../hooks/useApi'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { CountryGasOverview } from '../components/CountryGasOverview'
import { EnergyGas } from '../components/EnergyGas'
import { EnergyMacro } from '../components/EnergyMacro'
import { EnergyLongTerm } from '../components/EnergyLongTerm'
import { EnergyTrade } from '../components/EnergyTrade'
import { EnergyHistoryChart } from '../components/EnergyHistoryChart'
import { EnergyShipping } from '../components/EnergyShipping'
import { EnergyPortWatch } from '../components/EnergyPortWatch'
import { MarketContext } from '../components/MarketContext'
import { DatasetHealthPanel } from '../components/DataQuality'
import { CountryComparison, CountryDirectory, CountryPicker, useRecentCountries, useSelectedCountries } from '../components/EnergyExplorer'
import { parseCodes } from '../lib/energyExplorer'
import { useEmbedded } from '../lib/embedded'
import type { Country } from '../../shared/types/energy'

/** Compact header: breadcrumb back to Market Pulse, title, country finder. */
function ExplorerHeader({ title, subtitle, crumbs: all, actions }: {
  title: string;
  subtitle?: string;
  crumbs: Array<{
    label: string;
    to?: string
  }>;
  actions?: React.ReactNode
}) {
  // On a subject page the shell breadcrumb places the page: only the trail inside Energy (Countries / Germany) stays.
  const embedded = useEmbedded()
  const crumbs = embedded ? all.filter(c => c.to !== '/energy') : all
  return <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
    <div className="min-w-0">
      {embedded && crumbs.length < 2 ? null : <nav
        aria-label={embedded ? 'Energy section' : 'Breadcrumb'}
        className="flex flex-wrap items-center gap-1 text-[11px] text-muted"
      >
        {embedded ? null : <Link className="text-accent-text hover:underline" to="/">← Market Pulse</Link>}
        {crumbs.map(c => <span
          key={c.label}
          className="flex items-center gap-1"
        >
          <span aria-hidden>/</span>
          {c.to ? <Link
            className="hover:text-foreground"
            to={c.to}
          >
            {c.label}
          </Link> : <span className="text-subtle">
            {c.label}
          </span>}
        </span>)}
      </nav>}
      <h1 className="text-page mt-1 font-semibold text-foreground">{title}</h1>
      {subtitle ? <p className="mt-0.5 text-xs text-muted">{subtitle}</p> : null}
    </div>
    {actions}
  </div>
}

/** The single cross-country ranking panel; source sections no longer repeat their own. */
function Rankings({ metric }: { metric: string }) {
  const { data, loading, error } = useApi(signal => energyApi.catalog(undefined, 'overview', signal), [])
  if (loading) return <LoadingState label="Loading rankings…" />
  if (error || !data) return <ErrorState message={error || 'Rankings unavailable'} />
  return <GlobalOverview key={metric} catalog={data} initialMetric={metric} />
}

function CountriesView({ countries, counts }: { countries: Country[]; counts: Map<string, number> }) {
  const [params, setParams] = useSearchParams()
  const { selected, setSelected } = useSelectedCountries()
  const compareParam = params.get('compare')
  const [seeded, setSeeded] = useState(false)
  const selectedRef = useRef(selected)
  selectedRef.current = selected
  const compareParamRef = useRef(compareParam)
  compareParamRef.current = compareParam
  // A deep link replaces the comparison basket; basket edits then keep the URL shareable.
  useEffect(
    () => {
      const codes = parseCodes(compareParam)
      if (codes.length && codes.join() !== selectedRef.current.join()) setSelected(codes)
      setSeeded(true)
    },
    [compareParam, setSelected]
  )
  const selectedKey = selected.join(',')
  useEffect(() => {
    if (seeded && selectedKey !== (compareParamRef.current || '')) setParams(
      p => {
        if (selectedKey) p.set(
          'compare',
          selectedKey
        )
        else p.delete('compare')
        return p
      },
      { replace: true }
    )
  }, [seeded, selectedKey, setParams])
  const codes = (seeded ? selected : parseCodes(compareParam)).filter(code => countries.some(c => c.iso2 === code))
  const metric = params.get('metric') || 'production'
  return <div className="space-y-4">
    {codes.length ? <CountryComparison
      codes={codes}
      countries={countries}
      metric={metric}
      onMetric={m => setParams(
        p => {
          p.set(
            'metric',
            m
          )
          return p
        },
        { replace: true }
      )}
      onRemove={code => setSelected(codes.filter(c => c !== code))}
    />
      : <p className="rounded-lg border border-dashed border-edge px-3 py-2 text-xs text-muted">Tick countries in the directory below (or use “+ compare” in the finder) to chart them side by side on an identical definition.</p>}
    <CountryDirectory countries={countries} counts={counts} />
  </div>
}


function History({ id, catalog }: { id: string; catalog?: EnergySeries[] }) {
  const { data, loading, error } = useApi(signal => energyApi.history(id, signal), [id])
  if (loading) return <LoadingState label="Loading energy history…" />
  if (error || !data) return <ErrorState message={error || 'No history'} />
  return <EnergyHistoryChart key={id} history={data} catalog={catalog} />
}

function EnergySectionContent({ catalog, series, section, country, gasSection, panelCountry, selected, setSelected, counts }: {
  catalog: EnergyCatalog
  series: EnergySeries[]
  section: string
  country: Country | undefined
  gasSection: string | undefined
  panelCountry: string
  selected: string
  setSelected: (id: string) => void
  counts: Map<string, number>
}) {
  const active = series.find(s => s.id === selected) || (section === 'inventories' ? series.find(s => s.source === 'Eurostat' && s.product === 'crude' && s.scope.startsWith('eurostat:STKCL_NAT:')) : undefined) || series[0]

  if (section === 'data-sources') return <><DatasetHealthPanel /><SourceHealth catalog={catalog} /></>
  if (section === 'overview') return country ? <><CountryOverview series={series} /><CountryGasOverview catalog={catalog} country={country.iso2} /></> : null
  if (country && ['oil-balance', 'products'].includes(section)) return <CountryBalance series={series} products={section === 'products'} />
  if (section === 'drilling') return <EnergyDrilling key={country?.iso2 || 'global-drilling'} country={country?.iso2} />
  if (section === 'weather') return <EnergyWeather key={country?.iso2 || 'global-weather'} catalog={catalog} country={country?.iso2} />
  if (section === 'shipping' && !country) return gasSection === 'tanker-activity' ? <EnergyShipping /> : <EnergyPortWatch />
  if (section === 'aviation') return <EnergyAviation key={country?.iso2 || 'global-aviation'} catalog={catalog} country={country?.iso2} />
  if (section === 'gas-lng') {
    const otherGas = series.filter(s => !isGie(s) && s.source !== 'ENTSOG')
    const activeOtherGas = otherGas.find(s => s.id === selected) || otherGas[0]
    return <>
      {!country || series.some(s => isGie(s) || s.source === 'ENTSOG') ? <EnergyGas key={country?.iso2 || 'global-gas'} catalog={catalog} country={country?.iso2} /> : null}
      {country && activeOtherGas ? <details open className="rounded-xl border border-edge p-4 space-y-4">
        <summary className="cursor-pointer">Other gas and energy history</summary>
        <label className="block text-sm">Historical series<select
          className="mt-2 block w-full rounded border border-edge bg-ink p-2"
          value={activeOtherGas.id}
          onChange={e => setSelected(e.target.value)}
        >
          {otherGas.map(s => <option key={s.id} value={s.id}>{s.title} · {s.source} · {s.unit}</option>)}
        </select></label>
        <History key={activeOtherGas.id} id={activeOtherGas.id} catalog={otherGas} />
      </details> : null}
    </>
  }
  if (section === 'macro') return <>
    <EnergyMacro key={country?.iso2 || panelCountry} catalog={catalog} country={country?.iso2 || panelCountry} />
    {series.filter(s => s.source === 'FRED').map(s => <History key={s.id} id={s.id} catalog={series} />)}
  </>
  if (section === 'long-term') return <EnergyLongTerm key={country?.iso2 || 'global'} catalog={catalog} country={country?.iso2 || panelCountry} />
  if (section === 'trade') {
    const legacyTrade = series.filter(s => s.source !== 'UN Comtrade')
    const activeLegacy = legacyTrade.find(s => s.id === selected) || legacyTrade[0]
    return <>
      <DetailedPetroleumTrade key={country?.iso2 || 'global-customs'} country={country?.iso2} />
      {hasTradeData(catalog, country?.iso2) ? <EnergyTrade key={country?.iso2 || 'global'} catalog={catalog} country={country?.iso2} /> : <p className="text-sm text-muted">No synchronized bilateral Comtrade observations for this selection. Available national trade histories are below.</p>}
      {activeLegacy ? <details className="rounded-xl border border-edge p-4 space-y-4">
        <summary className="cursor-pointer">Other trade sources · separate definitions and units</summary>
        <label className="block text-sm">Historical series<select
          className="ml-3 rounded border border-edge bg-ink p-2"
          value={activeLegacy.id}
          onChange={e => setSelected(e.target.value)}
        >
          {legacyTrade.map(s => <option key={s.id} value={s.id}>{s.country} · {s.title} · {s.source} · {s.unit}</option>)}
        </select></label>
        <History key={activeLegacy.id} id={activeLegacy.id} catalog={series} />
      </details> : null}
    </>
  }
  if (section === 'countries' && !country) return <CountriesView countries={catalog.countries} counts={counts} />
  if (section === 'inventories' && !country) return null

  return <>
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted">
      <span>{series.length} available series</span>
      <Link className="text-accent-text" to="/energy/countries">Country directory & comparison →</Link>
      <Link className="text-accent-text" to="/">Market Pulse →</Link>
      {!country && section === 'overview' ? <>
        <Link className="text-accent-text" to="/markets/wti">Prices</Link>
        <Link className="text-accent-text" to="/cot/wti/managed-money">Positioning</Link>
      </> : null}
      {existingViews(section, country?.iso2).map(link => <Link key={link.to} className="text-accent-text" to={link.to}>{link.label}</Link>)}
    </div>
    {section === 'oil-balance' ? <p className="text-xs text-muted">Explore the available balance components below. A complete reconciled national oil balance has not yet been constructed.</p> : null}
    {active ? <>
      <label className="block text-[11px] text-muted">Historical series · {series.length} available<select
        value={active.id}
        onChange={e => setSelected(e.target.value)}
        className="mt-0.5 block w-full rounded-md border border-edge bg-ink px-2 py-1.5 text-sm text-foreground"
      >
        {series.map(s => <option key={s.id} value={s.id}>{s.country || s.region} · {s.title} · {s.source} · {s.frequency} · {s.unit}</option>)}
      </select></label>
      <History key={active.id} id={active.id} catalog={series} />
    </> : <p className="rounded-xl border border-edge bg-panel p-5 text-sm text-muted">No normalized series available for this section yet. Coverage will appear as datasets are added.</p>}
  </>
}

function EnergyCatalogFallback({ section, code, error }: { section: string; code?: string; error: string | null }) {
  const officialCode = code ? ({ CAN: 'CA', BRA: 'BR', NOR: 'NO', GBR: 'GB' } as Record<string, string>)[code.toUpperCase()] || code.toUpperCase() : undefined
  const usCode = code ? ['US', 'USA'].includes(code.toUpperCase()) ? 'US' : code.toUpperCase() : undefined
  const asianCode = code ? ({ IND: "IN", JPN: "JP", CHN: "CN", KOR: "KR" } as Record<string,string>)[code.toUpperCase()] || code.toUpperCase() : undefined
  const asianPanel = [
    "overview",
    "oil",
    "products",
    "consumption",
    "refining",
    "inventories",
    "production",
    "trade"
  ].includes(section) && (!asianCode || [
    "IN",
    "JP",
    "CN",
    "KR"
  ].includes(asianCode)) ? <AsianOil
    key={`${asianCode || "asia"}-${section}`}
    country={asianCode}
    section={section}
  /> : null
  return <div className="space-y-5">
    <ErrorState message={error || 'No energy catalog'} />
    {[
      'consumption',
      'aviation',
      'weather',
      'macro'
    ].includes(section) ? <MarketContext
      view={section}
      country={code}
    /> : null}
    {asianPanel}
    {[
      'production',
      'supply'
    ].includes(section) && (!officialCode || [
      'CA',
      'BR',
      'NO',
      'GB'
    ].includes(officialCode)) ? <OfficialProduction
      key={officialCode || 'global-production'}
      country={officialCode}
    /> : null}
    {section === 'trade' ? <DetailedPetroleumTrade country={usCode} /> : null}
    {[
      'inventories',
      'production',
      'trade'
    ].includes(section) ? <EiaPetroleum
      section={section}
      country={usCode}
    /> : null}
  </div>
}

export function EnergyPage() {
  const { country: code, section: requestedSection = 'overview', gasSection } = useParams()
  const section = ({
    demand:'consumption',
    'gas-energy':'gas-lng',
    'aviation-activity':'aviation',
    'macro-structural':'macro',
    activity:'shipping'
  } as Record<string,string>)[requestedSection] || requestedSection
  const countryScopedPanel = !code && ['inventories', 'products', 'refining', 'long-term', 'macro'].includes(section)
  const catalogView = section
  const [panelCountry, setPanelCountry] = useState('DE')
  const catalogCountry = code ? code : countryScopedPanel ? panelCountry : undefined
  const { data, loading, error } = useApi(signal => energyApi.catalog(catalogCountry, catalogView, signal), [catalogCountry, catalogView])
  const [selected, setSelected] = useState('')
  const { addRecent } = useRecentCountries()
  const country = data?.countries.find(c => c.iso2.toLowerCase() === code?.toLowerCase() || c.iso3.toLowerCase() === code?.toLowerCase())
  useEffect(() => {
    if (country?.iso2) addRecent(country.iso2)
  }, [country?.iso2, addRecent])
  const series = useMemo(
    () => data?.series.filter(s => (!code || s.country === country?.iso2 || (s.source === 'ENTSOG' && [
      s.origin_country,
      s.destination_country
    ].includes(country?.iso2 || ''))) && (!countryScopedPanel || s.country === panelCountry) && matches(
      s,
      section
    )).sort((a, b) => (a.country || a.region || '').localeCompare(b.country || b.region || '') || Number(b.metric === 'production') - Number(a.metric === 'production') || a.title.localeCompare(b.title) || a.frequency.localeCompare(b.frequency)) || [],
    [
      data,
      code,
      country?.iso2,
      section,
      panelCountry,
      countryScopedPanel
    ]
  )
  if (section === 'gulf-supply-disruptions' && !code) return <GulfDisruptions />
  // The regional inventory index is independent of the generic country shard.
  // A failed/unprepared Germany selector must not hide other inventory regions.
  if (section === 'inventories' && !code) return <div className="space-y-4">
    <ExplorerHeader
      title="Inventories"
      crumbs={[
        {
          label: 'Energy',
          to: '/energy'
        },
        { label: 'Inventories' }
      ]}
      subtitle="Regional stock histories, definitions and source coverage."
    />
    <RegionalInventories />
  </div>
  // Shipping generations have their own availability and integrity contracts.
  // An unrelated normalized energy-catalog outage must not hide those sources.
  if (section === 'shipping' && !code) return <div className="space-y-4">
    <ExplorerHeader
      title="Shipping"
      crumbs={[
        {
          label: 'Energy',
          to: '/energy'
        },
        { label: 'Shipping' }
      ]}
      subtitle="Ports, tanker activity and source coverage; cargo estimates remain separate from observations."
    />
    {gasSection === 'tanker-activity' ? <EnergyShipping /> : <EnergyPortWatch />}
  </div>
  if (loading) return <LoadingState label="Loading energy catalog…" />
  if (error || !data) return <EnergyCatalogFallback section={section} code={code} error={error} />
  if (code && !country) return <ErrorState message="Country not found. Use a canonical ISO2 or ISO3 code." />
  const allowedSections = (country ? countrySections : energySections).map(sectionSlug)
  if (!allowedSections.includes(section)) return <ErrorState message="Energy section not found. Choose a section from the navigation." />
  const failures = data.sync_runs.filter(run => run.status !== 'ok')
  const counts = new Map<string, number>(Object.entries(data.country_counts || {}))
  if (!data.country_counts) data.series.forEach(s => {
    if (s.country) counts.set(s.country, (counts.get(s.country) || 0) + 1)
  })
  const title = country ? country.display_name : section === 'overview' ? 'Global Oil & Energy' : energySections.find(label => sectionSlug(label) === section) || section
  const sectionLabel = (country ? countrySections : energySections).find(label => sectionSlug(label) === section)
  const crumbs = [
    {
      label: 'Energy',
      to: '/energy'
    },
    ...(country ? [
      {
        label: 'Countries',
        to: '/energy/countries'
      },
      {
        label: country.display_name,
        to: section === 'overview' ? undefined : `/energy/countries/${country.iso2}`
      }
    ] : []),
    ...(section !== 'overview' && sectionLabel ? [{ label: sectionLabel }] : [])
  ]
  const pickerSection = countrySections.map(sectionSlug).includes(section) ? section : undefined
  return <div className="space-y-4">
    <ExplorerHeader
      title={title}
      crumbs={crumbs}
      subtitle={country ? `${country.iso2} / ${country.iso3} · ${country.region}${country.subregion ? ` · ${country.subregion}` : ''} · ${counts.get(country.iso2) || series.length} series` : section === 'countries' ? `${data.countries.length} countries · search, filter by region, or select several to compare` : 'Source-attributed history at original frequencies.'}
      actions={<CountryPicker countries={data.countries} counts={counts} section={pickerSection} current={country?.iso2} />}
    />
    {country ? <nav
      className="-mx-1 flex gap-1 overflow-x-auto px-1 pb-1"
      aria-label="Country energy sections"
    >
      {countrySections.filter(label => label === 'Overview' || (data.country_sections?.[country.iso2] ? data.country_sections[country.iso2].includes(sectionSlug(label)) : data.series.some(s => (s.country === country.iso2 || (s.source === 'ENTSOG' && [
        s.origin_country,
        s.destination_country
      ].includes(country.iso2))) && hasNumericData(s) && matches(
        s,
        sectionSlug(label)
      )))).map(label =>
      <NavLink
          key={label}
          end
          to={`/energy/countries/${country.iso2}/${sectionSlug(label)}`}
          className={({ isActive }) => `whitespace-nowrap rounded-md px-2.5 py-1 text-xs font-medium ${isActive || (label === 'Overview' && section === 'overview') ? 'bg-accent/10 text-accent-text' : 'text-muted hover:bg-hover hover:text-foreground'}`}
        >
          {label}
        </NavLink>)}
    </nav> : null}
    {!data.published_at ? <p className="rounded-lg border border-edge bg-panel px-3 py-2 text-sm text-muted">Energy history has not been synchronized yet. Available coverage will appear after the next sync.</p> : null}
    {['consumption', 'aviation', 'weather', 'macro'].includes(section) ? <MarketContext view={section} country={country?.iso2} /> : null}
    {failures.length ? <details className="rounded-md border border-amber/20 px-3 py-1.5 text-xs text-amber-300">
      <summary className="cursor-pointer"><strong>Sync failure ·</strong> {failures.length} dataset{failures.length === 1 ? '' : 's'} in this view could not be refreshed; last successful snapshots are shown. Publisher reporting delays are flagged per series.</summary>
      <ul className="mt-2 space-y-1">
        {failures.map(r => <li key={`${r.source}/${r.dataset}`}>{r.source} / {r.dataset}: {r.detail || r.status}</li>)}
      </ul>
    </details> : null}
 {countryScopedPanel && section !== 'inventories' ? <label className="block text-xs text-muted">Country<select
      className="ml-2 rounded-md border border-edge bg-ink px-2 py-1.5 text-sm text-foreground"
      value={panelCountry}
      onChange={e => setPanelCountry(e.target.value)}
    >
      {data.countries.filter(c => !data.available_countries || data.available_countries.includes(c.iso2)).map(c => <option
        key={c.iso2}
        value={c.iso2}
      >{c.display_name} ({c.iso2})</option>)}
    </select></label> : null}
    {section === 'inventories' ? <RegionalInventories key={country?.iso2 || 'regions'} country={country?.iso2} /> : null}
    {!country && [
      'overview',
      'supply',
      'production',
      'consumption'
    ].includes(section) ? <Rankings metric={section === 'consumption' ? 'consumption' : 'production'} /> : null}
    {['overview', 'supply', 'production', 'consumption'].includes(section) ? <EiaInternational country={country?.iso2} /> : null}
    {[
      'supply',
      'inventories',
      'production',
      'trade'
    ].includes(section) ? <EiaPetroleum
      section={section}
      country={country?.iso2 || (countryScopedPanel ? panelCountry : undefined)}
    /> : null}
    {[
      'production',
      'supply'
    ].includes(section) && (!country || [
      'CA',
      'BR',
      'NO',
      'GB'
    ].includes(country.iso2)) ? <OfficialProduction
      key={country?.iso2 || 'global-production'}
      country={country?.iso2}
    /> : null}
    {[
      'overview',
      'oil',
      'products',
      'consumption',
      'refining',
      'inventories',
      'production',
      'trade'
    ].includes(section) && (!country || [
      'IN',
      'JP',
      'CN',
      'KR'
    ].includes(country.iso2)) && (!countryScopedPanel || [
      'IN',
      'JP',
      'CN',
      'KR'
    ].includes(panelCountry)) ? <AsianOil
      key={`${country?.iso2 || 'asia'}-${section}`}
      country={country?.iso2 || (countryScopedPanel ? panelCountry : undefined)}
      section={section}
    /> : null}
    <EnergySectionContent catalog={data} series={series} section={section} country={country} gasSection={gasSection} panelCountry={panelCountry} selected={selected} setSelected={setSelected} counts={counts} />
  </div>
}
