import { currentMacroSeries } from '../../../shared/macro/indicators'
import { useMemo, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { presetWindow } from '@savytskyi/charts/core/resolve'
import { TimeSeriesView, type TimeRegionSpec } from '@savytskyi/charts/views/TimeSeriesView'
import { NoData } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { PhysicalPanel as Panel, SourceLink } from '../../components/PhysicalEvidence'
import { formatValue } from '../../../shared/lib/format'
import type { EnergyHistory } from '../../../shared/types/energy'
import { Catalog, Histories, Select, Sources, periodLabel } from './MacroPages'
import { nberUrl, numericPoints, percentileRanks, recessionPeriods } from '../../../shared/macro/cycles'
import { macroTimeseries } from './history'
import type { MacroCatalog, MacroSeries } from '../../../shared/macro/indicators'
import { balanceGrowth, bankAssetCode, borrowing, changeWindows, changed, ecbMoneyCode, ecbPurchaseProgrammes, euroBanking, euroCost,
  euroHoldings, euroStress, fedBalance, fedProxyInputs, globalCreditCode, netLiquidity, reserveBanks, stressEpisodes,
  usBanking, usStress } from '../../../shared/macro/liquidity'

type PublishedCatalog = MacroCatalog & { generation: number }
type Input = { history: EnergyHistory; label: string; axis?: 'left' | 'right' }
const named = (history: EnergyHistory): Input => ({ history, label: history.meta.title })
const byCode = (histories: EnergyHistory[], code: string) => histories.find(history => history.meta.source_series_id === code)
const lookup = (catalog: PublishedCatalog, codes: string[]) => codes.flatMap(code => {
  const match = currentMacroSeries(catalog.series).find(series => series.source_series_id === code)
  return match ? [match] : []
})
const signed = (value: number | null | undefined, unit: string) =>
  value == null ? '—' : `${value > 0 ? '+' : ''}${formatValue(value, unit)}`

function Observations({ catalog, codes, children }: {
  catalog: PublishedCatalog; codes: string[]; children: (histories: EnergyHistory[]) => ReactNode
}) {
  const series = lookup(catalog, [...new Set(codes)])
  return series.length
    ? <Histories key={series.map(item => item.id).join('/')} generation={catalog.generation} series={series}>{children}</Histories>
    : <NoData label="These series are awaiting publication in the shared catalog." />
}

function HistoryChart({ inputs, recessions, zero, range = '10Y' }: {
  inputs: Input[]; recessions?: EnergyHistory; zero?: boolean; range?: string
}) {
  const resolved = useMemo(() => macroTimeseries(inputs), [inputs])
  const regions = useMemo<TimeRegionSpec[]>(() => recessionPeriods(recessions?.points ?? []).map(({ start, end }) => ({
    start: Date.parse(start), end: Date.parse(end), label: 'NBER U.S. recession', color: 'rgba(245, 185, 66, 0.16)',
  })), [recessions])
  if (!resolved.domain) return <NoData label="No matching observations for this selection." />
  return <>
    <TimeSeriesView key={inputs.map(({ history }) => `${history.meta.id}/${history.meta.unit}`).join(',') + range}
      resolved={resolved} regions={regions} height={300} brush range={presetWindow(resolved.domain, range)}
      references={zero ? [{ value: 0, label: 'Zero', axis: 'left' }] : undefined} />
    {regions.length ? <p className="text-xs text-muted"><SourceLink url={nberUrl} label="Shading shows NBER U.S. recessions" /></p> : null}
  </>
}

function Coverage({ histories }: { histories: EnergyHistory[] }) {
  return <details className="text-xs text-muted">
    <summary className="cursor-pointer py-2">Sources and vintage coverage</summary>
    <Sources histories={histories} />
  </details>
}

function Readings({ inputs }: { inputs: Input[] }) {
  return <div className="overflow-x-auto">
    <table className="w-full text-left text-xs">
      <thead className="text-muted"><tr>
        <th scope="col">Series</th><th scope="col">Period</th><th scope="col">Latest</th>
        <th scope="col">Change</th><th scope="col">Historical rank</th>
      </tr></thead>
      <tbody>{inputs.map(({ history, label }) => {
        const { meta, points } = history
        const latest = numericPoints(points).at(-1)
        if (!latest) return <tr key={meta.id} className="border-t border-edge">
          <th scope="row" className="py-2 pr-3 font-medium">{label}</th>
          <td colSpan={4}>Current observations unavailable</td>
        </tr>
        const rank = percentileRanks(points).get(latest.value)
        const windows = changeWindows[meta.frequency]
        return <tr key={meta.id} className="border-t border-edge">
          <th scope="row" className="py-2 pr-3 font-medium">{label}{meta.stale ? ' · Stale' : ''}</th>
          <td className="pr-3 whitespace-nowrap">{periodLabel(latest.date, meta.frequency)}</td>
          <td className="pr-3 font-mono whitespace-nowrap">{formatValue(latest.value, meta.unit)}</td>
          <td className="pr-3 whitespace-nowrap">{windows?.[0].map((periods, index) => {
            const delta = changed(history, periods)
            return <div key={periods}>{windows[1][index]} {signed(delta.points.find(point => point.date === latest.date)?.value, delta.meta.unit)}</div>
          })}</td>
          <td className="font-mono">{rank == null ? '—' : `${rank.toFixed(1)}%`}</td>
        </tr>
      })}</tbody>
    </table>
    <p className="mt-2 text-xs text-muted">Changes use exact observation periods. Historical ranks use the full numeric history of each displayed series.</p>
  </div>
}

function BankComparison({ catalog }: { catalog: PublishedCatalog }) {
  const [basis, setBasis] = useState('USD')
  const [bank, setBank] = useState('XM')
  const codes = reserveBanks.flatMap(({ code, currency }) => [bankAssetCode(code, currency), bankAssetCode(code, currency, true)])
  return <Panel title="Central bank total assets">
    <div className="flex flex-wrap gap-3">
      <Select title="Measure" value={basis} onChange={setBasis}>
        <option value="USD">U.S. dollar levels</option>
        <option value="native">Domestic-currency levels</option>
        <option value="growth">Domestic-currency growth, year over year</option>
      </Select>
      {basis === 'native' ? <Select title="Central bank" value={bank} onChange={setBank}>
        {reserveBanks.map(({ code, name }) => <option key={code} value={code}>{name}</option>)}
      </Select> : null}
    </div>
    <p className="text-xs text-muted">BIS monthly, break-adjusted totals. USD levels move with both domestic-currency assets and exchange rates.</p>
    <Observations catalog={catalog} codes={codes}>{histories => {
      const pairs = reserveBanks.map(({ code, currency, name }) => ({
        code, name, local: byCode(histories, bankAssetCode(code, currency)), usd: byCode(histories, bankAssetCode(code, currency, true)),
      }))
      const inputs = pairs.flatMap(({ code, name, local, usd }) => {
        const history = basis === 'USD' ? usd : local
        if (!history || (basis === 'native' && code !== bank)) return []
        return [{ label: name, history: basis === 'growth' ? changed(history, 12, true) : history }]
      })
      return <>
        <HistoryChart inputs={inputs} range="20Y" />
        <div className="overflow-x-auto"><table className="w-full text-left text-xs">
          <thead className="text-muted"><tr>
            {['Central bank', 'Domestic assets', 'USD assets', 'Matched month', 'Domestic YoY', 'USD YoY', 'FX translation'].map(label =>
              <th className="pr-3" scope="col" key={label}>{label}</th>)}
          </tr></thead>
          <tbody>{pairs.map(({ code, name, local, usd }) => {
            const growth = local && usd ? balanceGrowth(local, usd) : null
            return <tr key={code} className="border-t border-edge whitespace-nowrap">
              <th className="py-2 pr-3 font-medium" scope="row">{name}</th>
              {[local, usd].map((history, index) => {
                const latest = numericPoints(history?.points ?? []).at(-1)
                return <td className="pr-3" key={index}>{latest && history ? <>
                  {formatValue(
                    latest.value,
                    history.meta.unit
                  )} <span className="text-muted">
                    {latest.date.slice(
                      0,
                      7
                    )}
                    {history.meta.stale ? ' · Stale' : ''}
                  </span>
                </> : '—'}</td>
              })}
              <td className="pr-3">{growth?.date.slice(0, 7) ?? '—'}</td>
              <td className="pr-3 font-mono">{signed(growth?.native, '%')}</td>
              <td className="pr-3 font-mono">{signed(growth?.usd, '%')}</td>
              <td className="pr-3 font-mono">{signed(growth?.fx, 'pp')}</td>
            </tr>
          })}</tbody>
        </table></div>
        <p className="text-xs text-muted">FX translation is USD growth minus domestic-currency growth in the same month, including the interaction of asset growth and exchange-rate changes.</p>
        <Coverage histories={histories} />
      </>
    }}</Observations>
  </Panel>
}

function SeriesPanel({ catalog, title, codes, children, growthCodes = [] }: {
  catalog: PublishedCatalog; title: string; codes: string[]; children?: ReactNode; growthCodes?: string[]
}) {
  const [selection, select] = useState('')
  const [measure, setMeasure] = useState('level')
  const candidates = lookup(catalog, codes)
  const item: MacroSeries | undefined = candidates.find(series => series.source_series_id === selection) ?? candidates[0]
  const growth = !!item && growthCodes.includes(item.source_series_id)
  return <Panel title={title}>
    {item ? <>
      <div className="flex flex-wrap gap-3">
        <Select title="Series" value={item.source_series_id} onChange={select}>
          {candidates.map(series => <option key={series.id} value={series.source_series_id}>{series.title}</option>)}
        </Select>
        {growth ? <Select title="Measure" value={measure} onChange={setMeasure}>
          <option value="level">Published level</option><option value="growth">Annual growth</option>
        </Select> : null}
      </div>
      <Observations catalog={catalog} codes={[item.source_series_id]}>{([history]) => {
        const inputs = [named(growth && measure === 'growth' ? changed(history, history.meta.frequency === 'weekly' ? 52 : 12, true) : history)]
        return <><HistoryChart inputs={inputs} /><Readings inputs={inputs} /><Coverage histories={[history]} /></>
      }}</Observations>
    </> : <NoData label="These series are awaiting publication in the shared catalog." />}
    {children}
  </Panel>
}

function FedProxy({ catalog }: { catalog: PublishedCatalog }) {
  return <Panel title="U.S. net liquidity proxy">
    <p className="text-xs text-muted">Federal Reserve total assets minus the Treasury General Account and overnight Treasury reverse repos, in billions of
      USD. The calculation uses matching Wednesday observations and leaves other weeks blank.</p>
    <Observations catalog={catalog} codes={fedProxyInputs}>{histories => {
      const proxy = netLiquidity(byCode(histories, 'WALCL'), byCode(histories, 'WDTGAL'), byCode(histories, 'RRPONTSYD'))
      if (!proxy) return <NoData label="The proxy requires all three inputs." />
      const inputs = [named(proxy)]
      return <><HistoryChart inputs={inputs} /><Readings inputs={inputs} /><Coverage histories={histories} /></>
    }}</Observations>
  </Panel>
}

function Money({ catalog }: { catalog: PublishedCatalog }) {
  const [aggregate, setAggregate] = useState<'M1' | 'M2'>('M2')
  const [currency, setCurrency] = useState('USD')
  const [creditMeasure, setCreditMeasure] = useState('level')
  const us = `${aggregate}SL`
  const euro = ecbMoneyCode(aggregate, true)
  const credit = globalCreditCode(currency, creditMeasure === 'growth')
  return <>
    <Panel title="Money supply growth">
      <Select title="Aggregate" value={aggregate} onChange={value => setAggregate(value === 'M1' ? 'M1' : 'M2')}>
        <option value="M1">M1</option><option value="M2">M2</option>
      </Select>
      <Observations catalog={catalog} codes={[us, euro]}>{histories => {
        const inputs = histories.map(history => history.meta.source === 'ECB'
          ? { history, label: 'Euro area · ECB annual growth' }
          : { history: changed(history, 12, true), label: 'United States · level change YoY' })
        return <><HistoryChart inputs={inputs} zero /><Readings inputs={inputs} /><Coverage histories={histories} /></>
      }}</Observations>
      <p className="text-xs text-muted">Definitions vary by economy. ECB growth uses its index of notional stocks. U.S. M1 growth omits comparisons across the May 2020 definition change. <Link
        className="text-accent-text"
        to="/macro/finance-trade"
      >Compare World Bank broad money across economies</Link></p>
    </Panel>
    <SeriesPanel catalog={catalog} title="Money stocks and bank credit" codes={[
      'M1SL', 'M2SL', ecbMoneyCode('M1'), ecbMoneyCode('M2'), ...usBanking, ...euroBanking,
    ]} growthCodes={usBanking}>
      <p className="text-xs text-muted">U.S. bank loan and deposit growth compares observations 52 weeks apart. ECB bank credit and deposit series use
        published annual growth for the sectors named in each series.</p>
    </SeriesPanel>
    <Panel title="BIS global liquidity indicators">
      <div className="flex flex-wrap gap-3">
        <Select title="Currency of denomination" value={currency} onChange={setCurrency}>
          {['USD', 'EUR', 'JPY'].map(code => <option key={code}>{code}</option>)}
        </Select>
        <Select title="Measure" value={creditMeasure} onChange={setCreditMeasure}>
          <option value="level">Credit outstanding</option><option value="growth">BIS annual growth</option>
        </Select>
      </div>
      <Observations catalog={catalog} codes={[credit]}>{histories => {
        const inputs = histories.map(named)
        return <><HistoryChart inputs={inputs} /><Readings inputs={inputs} /><Coverage histories={histories} /></>
      }}</Observations>
      <p className="text-xs text-muted">Loans and debt securities extended to non-bank borrowers outside the currency’s home economy. BIS annual growth
        adjusts for exchange-rate changes and breaks.</p>
    </Panel>
  </>
}

function Conditions({ catalog }: { catalog: PublishedCatalog }) {
  const [stress, setStress] = useState('STLFSI4')
  const [cycle, setCycle] = useState('')
  const options = lookup(catalog, [...usStress, euroStress, ...borrowing, euroCost])
  const selected = options.find(series => series.source_series_id === stress) ?? options[0]
  const cycleOptions = lookup(catalog, ['USALOLITOAASTSAM', 'CFNAIMA3', 'UNRATE', 'T10Y2Y', 'ICSA'])
  return <>
    <Panel title="Financial conditions, credit and stress">
      <div className="flex flex-wrap gap-3">
        <Select title="Indicator" value={selected?.source_series_id ?? ''} onChange={setStress}>
          {options.map(series => <option key={series.id} value={series.source_series_id}>{series.title}</option>)}
        </Select>
        <Select title="Compare with a U.S. cycle indicator" value={cycle} onChange={setCycle}>
          <option value="">None</option>
          {cycleOptions.map(series => <option key={series.id} value={series.source_series_id}>{series.title}</option>)}
        </Select>
      </div>
      {selected ? <Observations catalog={catalog} codes={[selected.source_series_id, cycle, 'USREC']}>{histories => {
        const indicator = byCode(histories, selected.source_series_id)
        if (!indicator) return <NoData label="The selected indicator did not load." />
        const comparison = byCode(histories, cycle)
        const inputs: Input[] = [named(indicator), ...(comparison ? [{ ...named(comparison), axis: 'right' as const }] : [])]
        return <>
          <HistoryChart inputs={inputs} recessions={byCode(histories, 'USREC')} zero={usStress.includes(selected.source_series_id)} range="20Y" />
          <Readings inputs={inputs} /><Coverage histories={histories} />
        </>
      }}</Observations> : <NoData label="Financial conditions series are awaiting publication." />}
      <Link className="text-xs text-accent-text" to="/macro/cycles">Explore economic cycles</Link>
    </Panel>
    <Panel title="Historical U.S. financial stress">
      <Observations catalog={catalog} codes={['STLFSI4']}>{([history]) => {
        const episodes = stressEpisodes(history.points).slice(0, 6)
        return <>
          <p className="text-xs text-muted">The six highest peaks among runs of consecutive weeks with above-average stress (STLFSI4 above zero).</p>
          {episodes.length ? <ul className="grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-3">
            {episodes.map(({ start, end, peak }) => <li key={start} className="rounded border border-edge p-2">
              <span className="font-mono">{start}{end === start ? '' : ` to ${end}`}</span>
              <div className="text-muted">Peak {formatValue(peak, 'index')}</div>
            </li>)}
          </ul> : <NoData label="No above-average stress periods were found." />}
        </>
      }}</Observations>
    </Panel>
  </>
}

const tabs = [
  ['balance-sheets', 'Central bank balance sheets'],
  ['money', 'Money and bank credit'],
  ['conditions', 'Financial conditions'],
] as const

export default function LiquidityPage() {
  const [params, setParams] = useSearchParams()
  const tab = tabs.find(([id]) => id === params.get('view'))?.[0] ?? tabs[0][0]
  return <div className="space-y-4">
    <PageHeader eyebrow="Macro" title="Liquidity and financial conditions"
      subtitle="Central bank balance sheets, money, credit and market stress."
      sources={['us_macro', 'bis', 'ecb', 'world_bank']} />
    <nav aria-label="Liquidity research" className="flex flex-wrap gap-2">
      {tabs.map(([id, label]) => <button key={id} type="button" aria-pressed={tab === id}
        className={`rounded border px-3 py-1.5 text-sm ${tab === id ? 'border-accent text-accent-text' : 'border-edge text-foreground'}`}
        onClick={() => setParams({ view: id })}>{label}</button>)}
    </nav>
    <Catalog>{catalog => tab === 'money' ? <Money catalog={catalog} /> : tab === 'conditions' ? <Conditions catalog={catalog} /> : <>
      <BankComparison catalog={catalog} />
      <FedProxy catalog={catalog} />
      <SeriesPanel catalog={catalog} title="Balance-sheet components and securities holdings" codes={[...fedBalance, euroHoldings]}>
        <p className="text-xs text-muted">Select securities holdings to follow balance-sheet expansion and runoff. The Fed announced large-scale purchases in
          2008, 2010 and 2012, began runoff in October 2017, expanded holdings in 2020, and ran off securities again from June 2022 through November 2025.</p>
        <p className="flex flex-wrap gap-3 text-xs">
          <SourceLink
            url="https://www.federalreserve.gov/monetarypolicy/timeline-balance-sheet-policies.htm"
            label="Fed balance-sheet policy timeline"
          />
          <SourceLink url="https://www.federalreserve.gov/monetarypolicy/policy-normalization.htm" label="Fed runoff and normalization" />
        </p>
      </SeriesPanel>
      <SeriesPanel catalog={catalog} title="ECB asset purchase programmes" codes={ecbPurchaseProgrammes}>
        <p className="text-xs text-muted">The ECB publishes monthly net purchases at book value and separate month-end holdings for public sector bonds,
          corporate bonds, covered bonds and asset-backed securities. Holdings also reflect amortisation. <SourceLink
          url="https://www.ecb.europa.eu/mopo/implement/app/html/index.en.html"
          label="ECB programme definitions"
        /></p>
      </SeriesPanel>
    </>}</Catalog>
  </div>
}
