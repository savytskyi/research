import { dateInZone } from '../../../shared/lib/format.ts'
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import type { DatasetMeta, Frequency } from '@savytskyi/charts/core/types'
import { toLineColumns } from '@savytskyi/charts/core/columns'
import { getJson } from '../../charts/data/adapters'
import type { ComparisonSeries } from '@savytskyi/charts/engine/controller/line-chart'
import { ComparisonChart, type ComparisonSpec } from '@savytskyi/charts/views/ComparisonChart'
import { ErrorState, LoadingState, NoData } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { PhysicalPanel as Panel, SourceLink } from '../../components/PhysicalEvidence'
import { useApi } from '../../hooks/useApi'
import type { EnergyHistory, EnergyPoint } from '../../../shared/types/energy'
import { countries, type CalendarPage } from '../../../shared/macro/calendar'
import { geography, macroTimeseries } from './history'
import { bisPolicyRate, currentMacroSeries, yieldCurves, type MacroCatalog } from '../../../shared/macro/indicators'
import { Histories, Select, Sources } from './MacroPages'
import { nextFedOdds, policyCycles, policyFutures, rateProducts, type RateBar, type RateProduct } from '../../../shared/macro/policy'

const colors = ['#4cc9f0', '#f5b942', '#f4859b', '#a8cf87']
const percent = (rate: number) => `${rate.toFixed(2)}%`
const past = (years: number) => new Date(Date.now() - years * 365.25 * 86_400_000).toISOString().slice(0, 10)
const month = (value: string) => value.slice(0, 7)
const policyCode: Record<string, string> = { US: 'DFEDTARU', EA: 'ECBDFR' }

function series(id: string, label: string, points: EnergyPoint[], color: string, frequency: Frequency = 'daily', calendar: DatasetMeta['calendar'] = 'trading'): ComparisonSeries {
  return { id, label, unit: '%', color, kind: 'line', data: toLineColumns({
    kind: 'series', meta: { id, title: label, source: 'IBKR', unit: '%', frequency, calendar, timeBasis: 'period' },
    time: points.map(point => Date.parse(point.date)), value: points.map(point => point.value),
  }) }
}

function Meetings({ calendar, odds, economy }: { calendar: CalendarPage | null; odds: ReturnType<typeof nextFedOdds>; economy: string }) {
  const now = new Date()
  const upcoming = calendar?.releases.filter(row => calendar.events[row.event]?.unit === '%' &&
    row.actual == null && (row.scheduled_at
    ? Date.parse(row.scheduled_at) > +now
    : row.date >= dateInZone(now, row.publisher_timezone || 'UTC'))).reverse() ?? []
  return <Panel title="Upcoming rate decisions">
    {upcoming.length ? <ul className="divide-y divide-edge text-sm">
      {upcoming.map(row => <li key={`${row.event}-${row.date}`} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-2">
        <time dateTime={row.date} className="font-mono text-foreground">{row.date}</time>
        <Link className="text-accent-text hover:underline" to={`/macro/releases/${row.event}`}>{calendar?.events[row.event]?.name}</Link>
        {row.tentative ? <span className="text-xs text-muted">Tentative</span> : null}
        {odds?.date === row.date ? <span className="font-medium tabular-nums text-foreground">
          {Math.round(odds.probability * 100)}% {odds.change.toLowerCase()} 25 bp · {100 - Math.round(odds.probability * 100)}% hold
        </span> : null}
      </li>)}
    </ul> : <NoData label="No upcoming rate decisions are published for this economy." />}
    {calendar?.updated_at ? <p className="text-xs text-muted">Calendar checked {calendar.updated_at.slice(0, 10)}.</p> : null}
    {odds ? <p className="text-xs text-muted">Market-implied binary estimate from the {odds.session} Fed Funds close. Implied post-decision EFFR {percent(odds.after)}.</p>
      : economy === 'US' ? <p className="text-xs text-muted">Next-meeting odds are unavailable. A current calendar, a recent traded meeting-month contract and a supported 25 bp scenario are required.</p> : null}
  </Panel>
}

function Futures({ bars, products, onContract }: { bars: RateBar[]; products: readonly RateProduct[]; onContract: (id: number) => void }) {
  const [product, setProduct] = useState<RateProduct>(products.find(item => bars.some(bar => bar.product === item)) ?? products[0])
  const [sessionChoice, setSession] = useState('')
  const [comparisonChoice, setComparison] = useState('')
  const available = useMemo(() => bars.filter(bar => bar.product === product), [bars, product])
  const sessions = useMemo(() => [...new Set(available.map(bar => bar.session))].reverse(), [available])
  const session = sessions.includes(sessionChoice) ? sessionChoice : sessions[0]
  const compare = comparisonChoice < session && sessions.includes(comparisonChoice) ? comparisonChoice : ''
  const curve = useMemo(() => available.filter(bar => bar.session === session).sort((a, b) => a.start.localeCompare(b.start)), [available, session])
  const spec = useMemo<ComparisonSpec>(() => {
    const build = (rows: RateBar[], day: string, color: string) => series(day, day, rows.map(bar => ({
      date: bar.start, value: bar.implied,
    })).sort((a, b) => a.date.localeCompare(b.date)), color, product === 'ZQ' || product === 'ER3' ? 'monthly' : 'quarterly')
    return { axis: 'time', formatTime: ms => month(new Date(ms).toISOString()), series: [
      build(curve, session, colors[0]), ...(compare ? [build(available.filter(bar => bar.session === compare), compare, colors[1])] : []),
    ] }
  }, [available, compare, curve, product, session])
  return <Panel title="Futures-implied rate path">
    <div className="grid gap-3 sm:grid-cols-3">
      <Select title="Benchmark" value={product} onChange={value => {
        setProduct(value as RateProduct)
        setSession('')
        setComparison('')
        onContract(0)
      }}>
        {products.map(item => <option key={item} value={item}>{rateProducts[item]}</option>)}
      </Select>
      {session ? <>
        <Select title="IBKR trading session" value={session} onChange={setSession}>
          {sessions.map(day => <option key={day} value={day}>{day}</option>)}
        </Select>
        <Select title="Compare session" value={compare} onChange={setComparison}>
          <option value="">Select a session</option>
          {sessions.filter(day => day < session).map(day => <option key={day} value={day}>{day}</option>)}
        </Select>
      </> : null}
    </div>
    {curve.length ? <>
      <ComparisonChart spec={spec} height={270} ariaLabel="Expected benchmark rate by contract reference period" />
      <div className="max-h-64 overflow-auto">
        <table className="w-full text-left text-xs leading-6 tabular-nums">
          <thead className="sticky top-0 bg-ink text-muted"><tr>
            <th scope="col">Contract</th><th scope="col">Reference period</th><th scope="col">Close</th><th scope="col">Implied</th>
            {compare ? <th scope="col">Change (bp)</th> : null}
          </tr></thead>
          <tbody>{curve.map(bar => {
            const prior = compare ? available.find(item => item.session === compare && item.conId === bar.conId) : undefined
            return <tr className="border-t border-edge" key={bar.conId}>
              <th
                scope="row"
                className="font-medium"
              >
                <button
                  type="button"
                  className="text-accent-text hover:underline"
                  onClick={() => onContract(bar.conId)}
                >
                  {bar.contract}
                </button>
              </th>
              <td>{bar.start} → {bar.end}</td>
              <td>{bar.price.toFixed(4)}</td>
              <td>{percent(bar.implied)}</td>
              {compare ? <td>{prior ? ((bar.implied - prior.implied) * 100).toFixed(1) : '—'}</td> : null}
            </tr>
          })}</tbody>
        </table>
      </div>
      <p className="text-xs text-muted">Reference periods end before the displayed end date. Select a contract to overlay its pricing history below.</p>
    </> : <NoData label="No traded IBKR daily closes have been collected for this benchmark." />}
    <p className="text-xs text-muted">Each rate is 100 minus the IBKR daily close. An accrual period already underway includes realized rates. The curve
      shows market pricing for overnight benchmarks and can reflect term premia and benchmark spreads. Economist
      forecasts and official projections are separate.</p>
  </Panel>
}

function History({ histories, bars, contract, setContract, economy }: {
  histories: EnergyHistory[]; bars: RateBar[]; contract: number; setContract: (id: number) => void; economy: string
}) {
  const [years, setYears] = useState('5')
  const contracts = [...new Map([...bars].reverse().map(bar => [bar.conId, bar])).values()]
  const policy = histories.find(item => [policyCode[economy], bisPolicyRate].includes(item.meta.source_series_id))
  const latest = policy?.points.filter(point => point.value != null).at(-1)
  const cycles = useMemo(() => policy ? policyCycles(policy.points, policy.meta.frequency === 'monthly' ? 45 : 7) : [], [policy])
  const start = years === 'all' ? '' : past(Number(years))
  const spec = useMemo<ComparisonSpec>(() => {
    const lines: ComparisonSeries[] = histories.map((item, index) => {
      const cpi = item.meta.source_series_id === 'CPIAUCSL'
      const label = cpi ? 'CPI inflation (YoY)' : item.meta.title
      const resolved = macroTimeseries([{ label, history: item }], cpi ? 'yoy_pct' : 'level')
      const data = resolved.series[0]?.source
      return series(item.meta.id, label, data ? data.value.flatMap((value, i) => {
        const date = new Date(data.time[i]).toISOString().slice(0, 10)
        return date >= start ? [{ date, value }] : []
      }) : [], colors[index % colors.length], item.meta.frequency, data?.meta.calendar)
    })
    const history = bars.filter(bar => bar.conId === contract && bar.session >= start)
    if (history.length) lines.push({ ...series('future', `${history[0].contract} implied rate`,
      history.map(bar => ({ date: bar.session, value: bar.implied })), '#b89cff'), dash: [4, 3] })
    return { axis: 'time', series: lines }
  }, [bars, contract, histories, start])
  return <>
    <Panel title="Policy rates, inflation and government yields">
      {latest && policy ? <p className="text-sm text-foreground">{policy.meta.title} <strong className="font-mono">{percent(latest.value!)}</strong>
        {' · '}{policy.meta.frequency === 'monthly' ? month(latest.date) : latest.date}</p> : null}
      <div className="flex flex-wrap gap-3">
        <Select title="History" value={years} onChange={setYears}>
          <option value="1">1 year</option><option value="5">5 years</option><option value="all">All history</option>
        </Select>
        {contracts.length ? <Select title="Overlay a listed future" value={String(contract)} onChange={value => setContract(Number(value))}>
          <option value="0">No contract</option>
          {contracts.map(bar => <option
            key={bar.conId}
            value={bar.conId}
          >{bar.contract} · {rateProducts[bar.product].split(' · ')[0]} · {month(bar.start)}</option>)}
        </Select> : null}
      </div>
      {spec.series.some(line => line.data.present.some(value => value)) ? <ComparisonChart
        spec={spec}
        brush
        height={300}
        ariaLabel="Policy, inflation, yields and selected futures history"
      /> :
        <NoData label="No observations are published in this period." />}
      {contract ? <p className="text-xs text-muted">The futures overlay follows one contract by trading session. Its reference period stays fixed.</p> : null}
      <Sources histories={histories} />
    </Panel>
    <Panel title="Tightening and easing cycles">
      {cycles.length ? <div className="max-h-72 overflow-auto">
        <table className="w-full text-left text-xs leading-6 tabular-nums">
          <thead className="sticky top-0 bg-ink text-muted"><tr>
            <th scope="col">Cycle</th><th scope="col">First move</th><th scope="col">Last move</th><th scope="col">Rate</th><th scope="col">Change (bp)</th>
          </tr></thead>
          <tbody>{cycles.map(row => <tr key={row.start} className="border-t border-edge">
            <th scope="row" className="font-medium">{row.direction}</th>
            <td>{policy?.meta.frequency === 'monthly' ? month(row.start) : row.start}</td>
            <td>{policy?.meta.frequency === 'monthly' ? month(row.end) : row.end}</td>
            <td>{percent(row.from)} → {percent(row.to)}</td><td>{Math.round((row.to - row.from) * 100)}</td>
          </tr>)}</tbody>
        </table>
      </div> : <NoData label="No directional changes are available in the published policy history." />}
      <p className="text-xs text-muted">Moves in the same direction count as one cycle, including intervening holds. Dates follow the source’s observation frequency.</p>
    </Panel>
  </>
}

function EconomyPolicy({ catalog, economy, catalogLoading }: {
  catalog: MacroCatalog | null; economy: string; catalogLoading: boolean
}) {
  const [contract, setContract] = useState(0)
  const products = policyFutures[economy]
  const markets = useApi((signal) => products ? getJson<RateBar[]>(`/api/macro/rate-futures?economy=${economy}`, signal) : Promise.resolve([]), [economy])
  const calendar = useApi((signal) => {
    const from = new Date(Date.now() - 45 * 86_400_000).toISOString().slice(0, 10)
    const search = new URLSearchParams({ view: 'all', from, country: economy, category: 'Monetary policy' })
    return getJson<CalendarPage>(`/api/macro/calendar?${search}`, signal)
  }, [economy])
  const geo = economy === 'EA' ? 'Euro area' : economy
  const current = currentMacroSeries(catalog?.series ?? [])
  const byCode = (code: string, target = geo) => current.find(item => item.source_series_id === code && geography(item) === target)
  const policy = byCode(policyCode[economy]) ?? byCode(bisPolicyRate)
  const context = economy === 'US' ? ['CPIAUCSL', 'DGS2', 'DGS10']
    : economy === 'EA' ? ['hicp', yieldCurves[1].maturities[1].id, yieldCurves[1].maturities[3].id]
      : ['FP.CPI.TOTL.ZG', `IRLTLT01${economy}M156N`]
  const published = [policy, ...context.map(code => byCode(code))].filter(item => item != null)
  const bars = markets.data ?? []
  const effrSeries = economy === 'US' ? byCode('DFF') : undefined
  const effr = useApi((signal) => effrSeries && catalog?.generation
    ? getJson<EnergyHistory>(`/api/macro/history?id=${effrSeries.id}&generation=${catalog.generation}`, signal)
    : Promise.resolve(null), [effrSeries?.id, catalog?.generation])
  const odds = effr.data && calendar.data ? nextFedOdds(bars, effr.data.points, calendar.data, new Date()) : null

  return <>
    {calendar.loading ? <LoadingState compact label="Loading meeting dates…" /> : calendar.error
      ? <ErrorState message={calendar.error} /> : <Meetings calendar={calendar.data} odds={odds} economy={economy} />}
    {products && (markets.loading ? <LoadingState compact label="Loading futures…" /> :
      markets.error ? <ErrorState message={markets.error} /> :
        <Futures bars={bars} products={products} onContract={setContract} />)}
    {published.length && catalog?.generation ? <Histories generation={catalog.generation} series={published}>
      {histories => <History histories={histories} bars={bars} contract={contract} setContract={setContract} economy={economy} />}
    </Histories> : catalogLoading ? <LoadingState compact label="Loading the macro catalog…" /> :
      <NoData label="No policy history is published for this economy." />}
    <details className="rounded border border-edge p-3 text-xs text-muted">
      <summary className="cursor-pointer">Sources and calculation assumptions</summary>
      <p className="mt-2">The Fed estimate uses a single scheduled decision and one ZQ contract. Realized EFFR through the last observation
        before the quote is used where available. The latest known EFFR is held through decision day and the change
        starts the next day. The implied move is divided by 25 bp to estimate hold versus one hike or cut. A constant
        basis, no other intervention and no premium are assumed. The estimate is withheld for stale inputs, thin
        trading, short pre- or post-decision windows and ambiguous pricing.</p>
      <p className="mt-2"><SourceLink
        label="CME Fed Funds"
        url="https://www.cmegroup.com/markets/interest-rates/stirs/30-day-federal-fund/specs.html"
      /> · <SourceLink
          label="CME SOFR"
          url="https://www.cmegroup.com/education/courses/understanding-stir-futures/trading-sofr-futures"
        /> · <SourceLink
          label="ICE €STR"
          url="https://www.ice.com/products/82908552"
        /> · <SourceLink
          label="ICE SONIA"
          url="https://www.ice.com/products/68361266"
        /></p>
    </details>
  </>
}

export default function MonetaryPolicyPage() {
  const [economy, setEconomy] = useState('US')
  const { data: catalog, loading, error } = useApi((signal) => getJson<MacroCatalog>('/api/macro/catalog', signal))
  const labels = new Map(Object.entries(countries))
  for (const item of catalog?.series ?? []) {
    if (item.source_series_id !== bisPolicyRate || !item.country || labels.has(item.country)) continue
    const name = catalog?.countries.find(country => country.iso2 === item.country)?.display_name ?? item.country
    labels.set(item.country, name)
  }
  return <div className="space-y-4">
    <PageHeader eyebrow="Macro · Fixed income" title="Monetary policy"
      subtitle="Central bank decisions, policy rate cycles and market-implied overnight rates." />
    {error ? <ErrorState message={error} /> : null}
    <Select title="Economy" value={economy} onChange={setEconomy}>
      {[...labels].map(([code, name]) => <option key={code} value={code}>{name}</option>)}
    </Select>
    <EconomyPolicy key={economy} catalog={catalog} economy={economy} catalogLoading={loading} />
  </div>
}
