import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import type { SeriesDataset } from '@savytskyi/charts/core/types'
import { LoadingState } from '../../components/LoadingState.tsx'
import { ContentPanel } from '../../components/ContentPanel.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { loadPeers, type Distribution, type PeerComparison } from './data.ts'
import { useEquityPreferences } from '../../lib/equityPreferences.ts'
import { ResearchChart } from '../../components/ResearchChart.tsx'
import { compactFormat } from '../../lib/numbers.ts'

const control = 'rounded-md border border-edge bg-panel px-2 py-1.5 text-sm text-white'
const annual = [
  ['revenue', 'Revenue'], ['revenue_growth', 'Revenue growth YoY', '%'],
  ['net_income', 'Net income'], ['earnings_growth', 'Earnings growth YoY', '%'],
  ['gross_margin', 'Gross margin', '%'], ['operating_margin', 'Operating margin', '%'],
  ['net_margin', 'Net margin', '%'], ['roe', 'ROE', '%'], ['roic', 'ROIC', '%'],
  ['assets', 'Total assets'], ['cash', 'Cash and equivalents'], ['equity', 'Shareholders’ equity'],
  ['liabilities', 'Total liabilities'], ['debt', 'Financial debt'], ['debt_to_equity', 'Debt/equity', '×'],
  ['current_ratio', 'Current ratio', '×'], ['operating_cash_flow', 'Operating cash flow'],
  ['free_cash_flow', 'Free cash flow'], ['dividends_paid', 'Cash dividends paid'],
  ['dividend_payout', 'Dividend payout', '%'],
] as const
const valuation = [
  ['pe', 'P/E', '×'], ['ps', 'P/S', '×'], ['pb', 'P/B', '×'], ['ev_ebitda', 'EV/EBITDA', '×'],
  ['fcf_yield', 'Free cash flow yield', '%'], ['dividends_to_cap', 'Cash dividends / market cap', '%'],
] as const
const groups = [['industry', 'Industry'], ['sector', 'Sector'], ['market', 'S&P 500']] as const
const cell = 'whitespace-nowrap px-3 py-2'
const number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 })

function format(value: unknown, unit: string | undefined, currency: string) {
  if (typeof value !== 'number') return '—'
  return unit ? `${number.format(value)}${unit}` : `${currency} ${compactFormat.format(value)}`
}

function DistributionCell({ stats, unit, currency }: { stats?: Distribution; unit?: string; currency: string }) {
  if (!stats) return <td className={cell}>— <span className="text-muted">(n=0)</span></td>
  const show = (value: number) => format(value, unit, currency)
  return <td className={cell}>
    <span className="font-mono">{show(stats.median)}</span> <span className="text-muted">(n={stats.n})</span>
    <span className="block text-muted" title={`Range ${show(stats.min)} to ${show(stats.max)}`}>
      {show(stats.p25)} to {show(stats.p75)}
    </span>
  </td>
}

function Comparison({ data, id }: { data: PeerComparison; id: string }) {
  const { value, save, error } = useEquityPreferences<string[] | null>(`peers.${id}`, null)
  const [picked, setPicked] = useState('')
  const [year, setYear] = useState('')
  const [metric, setMetric] = useState<string>('revenue_growth')
  const [view, setView] = useState<'annual' | 'valuation'>('annual')
  const target = data.target
  const anchor = year || data.years.at(-1) || ''
  const selectedIds = Array.isArray(value) ? value : data.suggested
  const rows = useMemo(() => new Map(data.rows.map(row => [row.id, row])), [data.rows])
  const choices = useMemo(() => new Map(data.options.map(choice => [choice.id, choice])), [data.options])
  const selected = selectedIds.flatMap(key => choices.get(key) ?? [])
  const enabled = view === 'annual'
  const chartMetric = annual.find(row => row[0] === metric) ?? annual[1]
  const datasets = useMemo<SeriesDataset[]>(() => {
    const [key, , unit] = chartMetric
    const scale = unit ? 1 : 1e9
    const time = data.years.map(date => Date.parse(date))
    const series = (id: string, title: string, values: Array<number | undefined>): SeriesDataset => ({
      kind: 'series', meta: { id, title, source: 'SEC filings', unit: unit ?? `${data.currency} bn`,
        frequency: 'annual', timeBasis: 'period' },
      time, value: values.map(value => value == null ? null : value / scale),
    })
    return [
      ...[target, ...selectedIds.map(id => rows.get(id))].flatMap(row => row ? [
        series(row.id, row.symbol, data.years.map(year => row.periods[year]?.metrics[key]))
      ] : []),
      ...groups.map(([group, label]) => series(group, `${label} median`, data.years.map(
        year => data.groups[group].annual[year]?.[key]?.median))),
    ]
  }, [chartMetric, data, target, selectedIds, rows])

  if (!target) return <p className="text-sm text-muted">Peer comparisons become available after the company’s SEC filings are collected.</p>
  const columns = [target, ...selected]
  return <div className="space-y-4">
    <ContentPanel title="Peers &amp; Industry" sources={[]} subtitle={[data.industry, data.sector, data.currency].filter(Boolean).join(' · ')}>
      <div className="flex flex-wrap items-end gap-3">
        <label className="grid gap-1 text-xs text-muted">Add a peer
          <select className={control} value={picked} onChange={event => setPicked(event.target.value)}>
            <option value="">Select a company</option>
            {data.options.filter(choice => !selectedIds.includes(choice.id)).sort((a, b) => a.symbol.localeCompare(b.symbol))
              .map(choice => <option key={choice.id} value={choice.id}>{choice.symbol} · {choice.name}</option>)}
          </select>
        </label>
        <button type="button" className={control} disabled={!picked || selected.length >= 10}
          onClick={() => {
            save([...selectedIds, picked])
            setPicked('')
          }}>Add peer</button>
        <button type="button" className={control} onClick={() => save(null)}>Reset to industry peers</button>
      </div>
      {selected.length ? <ul className="flex flex-wrap gap-2">
        {selected.map(peer => <li key={peer.id}>
          <button type="button" className={control} aria-label={`Remove ${peer.symbol} from peers`}
            onClick={() => save(selectedIds.filter(key => key !== peer.id))}>{peer.symbol} ×</button>
        </li>)}
      </ul> : <p className="text-sm text-muted">Add companies to compare them individually.</p>}
      {error && <p className="text-sm text-muted" role="status">{error}</p>}
      <p className="text-xs text-muted">{groups.map(([key, label]) => {
        const group = data.groups[key]
        return `${label} ${group.covered}/${group.companies} with matched annual filings`
      }).join(' · ')}</p>
    </ContentPanel>
    <ContentPanel title="Comparison" sources={[]} actions={<>
      <label className="flex items-center gap-2 text-xs text-muted">Measures
        <select className={control} value={view} onChange={event => setView(event.target.value as typeof view)}>
          <option value="annual">Annual fundamentals</option><option value="valuation">Latest valuation</option>
        </select>
      </label>
      {enabled && <label className="flex items-center gap-2 text-xs text-muted">Fiscal period ending
        <select className={control} value={anchor} onChange={event => setYear(event.target.value)}>
          {[...data.years].reverse().map(date => <option key={date} value={date}>{date}</option>)}
        </select>
      </label>}
    </>}>
      <p className="text-xs text-muted">{enabled
        ? 'Compares full fiscal years ending within 150 days of the selected date, using SEC filings in the same currency.'
        : 'Uses recent prices and trailing four-quarter earnings and cash flows. Eligible fiscal period ends are within 100 days of the selected company’s latest filing period.'}
        {' '}Group values show the median, middle 50%, and contributing companies per metric. Industry coverage uses issuers with
          an SEC classification. — indicates unavailable data.</p>
      <div className="overflow-x-auto">
        <table className="w-full text-right text-xs" aria-label="Peer and industry comparison">
          <thead className="border-b border-edge text-muted"><tr>
            <th scope="col" className={`${cell} sticky left-0 bg-ink text-left`}>Metric</th>
            {columns.map((company, index) => {
              const row = index === 0 ? target : rows.get(company.id)
              return <th scope="col" className={cell} key={company.id}>
                {index === 0 ? company.symbol : <Link
                  className="text-accent-text hover:underline"
                  to={`/equities/companies/${company.id}?tab=peers`}
                >
                  {company.symbol}
                </Link>}
                <span className="block font-normal">{enabled ? row?.periods[anchor]?.end ?? '—' :
                  String(row?.valuation.price_date ?? '—')}</span>
              </th>
            })}
            {groups.map(([key, label]) => <th scope="col" className={cell} key={key}>{label}</th>)}
          </tr></thead>
          <tbody className="divide-y divide-edge">
            {(enabled ? annual : valuation).map(([key, label, unit]) => <tr key={key}>
              <th scope="row" className={`${cell} sticky left-0 bg-panel text-left font-medium text-foreground`}>{label}</th>
              {columns.map((company, index) => {
                const row = index === 0 ? target : rows.get(company.id)
                return <td key={company.id} className={`${cell} font-mono`}>{format(
                  enabled ? row?.periods[anchor]?.metrics[key] : row?.valuation[key], unit, data.currency)}</td>
              })}
              {groups.map(([group]) => <DistributionCell key={group} unit={unit} currency={data.currency}
                stats={enabled ? data.groups[group].annual[anchor]?.[key] : data.groups[group].valuation[key]} />)}
            </tr>)}
          </tbody>
        </table>
      </div>
    </ContentPanel>
    {enabled && <ContentPanel title="Historical comparison" sources={[]} actions={
      <label className="flex items-center gap-2 text-xs text-muted">Metric
        <select className={control} value={metric} onChange={event => setMetric(event.target.value)}>
          {annual.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </label>
    }>
      <ResearchChart title={chartMetric[1]} datasets={datasets} />
      <p className="text-xs text-muted">Each point uses the corresponding fiscal-year comparison window. Group contributors can change over time.</p>
    </ContentPanel>}
  </div>
}

export function Peers({ id }: { id: string }) {
  const { data, error, loading } = useApi(signal => loadPeers(id, signal), [id])
  if (loading) return <LoadingState compact label="Loading peer comparisons…" />
  if (error || !data) return <p className="text-sm text-negative" role="alert">{error ?? 'Peer comparison unavailable'}</p>
  return <Comparison data={data} id={id} />
}
