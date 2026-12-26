import { useEffect, useMemo, useState } from 'react'
import { CompanyEarnings } from './Earnings.tsx'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import type { SeriesDataset } from '@savytskyi/charts/core/types'
import { LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { ContentPanel } from '../../components/ContentPanel.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { loadResearch, loadValuationHistory, providers, refreshOverview, type CompanyResearch, type ResearchPeriod } from './data.ts'
import { dailyRatios, filingRatio, missingDays, statementNote, unavailableText } from './valuation.ts'

import { ResearchChart } from '../../components/ResearchChart.tsx'
import { CompanyOwnership } from './Ownership.tsx'
import { Peers } from './Peers.tsx'
import { compactFormat } from '../../lib/numbers.ts'

const controls = 'rounded-md border border-edge bg-panel px-2 py-1.5 text-sm text-white'
const link = 'text-accent-text hover:underline'
const tableCell = 'whitespace-nowrap px-3 py-2'
const decimal = new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const tabs = ['Income statement', 'Balance sheet', 'Cash flow', 'Valuation', 'Profitability'] as const
type Section = typeof tabs[number]
type Metric = { key: string; label: string; unit?: '%' | '×' | 'per share' | 'shares' }
const sections: Record<Section, Metric[]> = {
  'Income statement': [
    { key: 'revenue', label: 'Revenue' }, { key: 'cost_of_revenue', label: 'Cost of revenue' },
    { key: 'gross_profit', label: 'Gross profit' }, { key: 'operating_income', label: 'Operating income' },
    { key: 'pretax_income', label: 'Pretax income' }, { key: 'income_tax', label: 'Income tax' },
    { key: 'net_income', label: 'Net income' }, { key: 'eps', label: 'Diluted EPS', unit: 'per share' },
  ],
  'Balance sheet': [
    { key: 'assets', label: 'Total assets' }, { key: 'attemptassets', label: 'Current assets' },
    { key: 'cash', label: 'Cash and equivalents' }, { key: 'short_term_investments', label: 'Short-term investments' },
    { key: 'receivables', label: 'Accounts receivable' }, { key: 'inventory', label: 'Inventory' },
    { key: 'liabilities', label: 'Total liabilities' }, { key: 'attemptliabilities', label: 'Current liabilities' },
    { key: 'debt', label: 'Financial debt' }, { key: 'finance_leases', label: 'Finance lease liabilities' },
    { key: 'equity', label: 'Shareholders’ equity' }, { key: 'shares', label: 'Shares outstanding', unit: 'shares' },
  ],
  'Cash flow': [
    { key: 'operating_cash_flow', label: 'Operating cash flow' }, { key: 'investing_cash_flow', label: 'Investing cash flow' },
    { key: 'financing_cash_flow', label: 'Financing cash flow' }, { key: 'capex', label: 'Capital expenditure' },
    { key: 'free_cash_flow', label: 'Free cash flow' }, { key: 'depreciation', label: 'Depreciation and amortization' },
    { key: 'dividends_paid', label: 'Dividends paid' }, { key: 'repurchases', label: 'Share repurchases' },
  ],
  'Valuation': [
    { key: 'pe', label: 'P/E', unit: '×' }, { key: 'ps', label: 'P/S', unit: '×' }, { key: 'pb', label: 'P/B', unit: '×' },
    { key: 'ev_ebitda', label: 'EV/EBITDA', unit: '×' }, { key: 'fcf_yield', label: 'Free cash flow yield', unit: '%' },
    { key: 'dividend_yield', label: 'Dividend yield', unit: '%' }, { key: 'market_cap', label: 'Market capitalization' },
    { key: 'price', label: 'First close after filing', unit: 'per share' },
  ],
  'Profitability': [
    { key: 'gross_margin', label: 'Gross margin', unit: '%' }, { key: 'operating_margin', label: 'Operating margin', unit: '%' },
    { key: 'net_margin', label: 'Net margin', unit: '%' }, { key: 'revenue_growth', label: 'Revenue growth YoY', unit: '%' },
    { key: 'eps_growth', label: 'Diluted EPS growth YoY', unit: '%' }, { key: 'roe', label: 'ROE', unit: '%' },
    { key: 'roa', label: 'ROA', unit: '%' }, { key: 'roic', label: 'ROIC', unit: '%' },
  ],
}
const featured: Record<Section, string[]> = {
  'Income statement': ['revenue', 'gross_profit', 'net_income'],
  'Balance sheet': ['cash', 'debt', 'equity'],
  'Cash flow': ['operating_cash_flow', 'capex', 'free_cash_flow'],
  'Valuation': ['pe', 'ps', 'ev_ebitda'],
  'Profitability': ['gross_margin', 'operating_margin', 'net_margin'],
}
const headline: Metric[] = [
  { key: 'market_cap', label: 'Market cap' }, { key: 'shares', label: 'Shares outstanding', unit: 'shares' },
  { key: 'price', label: 'Latest valuation price', unit: 'per share' }, ...sections.Valuation.slice(0, 6),
]

function display(value: unknown, metric: Metric, currency: string) {
  if (typeof value !== 'number') return '—'
  if (metric.unit === 'shares') return compactFormat.format(value)
  if (metric.unit === 'per share') return `${currency} ${decimal.format(value)}`
  if (metric.unit) return `${decimal.format(value)}${metric.unit}`
  return `${currency} ${compactFormat.format(value)}`
}

function periodLabel(row: ResearchPeriod) {
  return `FY ${row.fiscal_year}${row.quarter ? ` Q${row.quarter}` : ''}`
}

function filingUrl(cik: string, accession: string) {
  return `https://www.sec.gov/Archives/edgar/data/${Number(cik)}/${accession.replaceAll('-', '')}/${accession}-index.html`
}

function DailyValuation({ id, currency }: { id: string; currency: string }) {
  const [key, setKey] = useState('pe')
  const { data, loading, error } = useApi(signal => loadValuationHistory(id, signal), [id])
  const metric = sections.Valuation.find(row => row.key === key)!
  const datasets = useMemo(() => data ? [dailyRatios(data, key, metric.label,
    key === 'market_cap' ? `${currency} bn` : metric.unit ?? currency)] : [], [currency, data, key, metric])
  const missing = data ? missingDays(data, key) : []
  return <section className="space-y-3 border-t border-edge pt-4" aria-label="Daily historical ratios">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-sm font-medium text-white">Daily historical ratios</h3>
      <label className="flex items-center gap-2 text-xs text-muted">Daily ratio
        <select className={controls} value={key} onChange={event => setKey(event.target.value)}>
          {sections.Valuation.filter(row => row.key !== 'price').map(row => <option key={row.key} value={row.key}>{row.label}</option>)}
        </select>
      </label>
    </div>
    {loading ? <LoadingState label="Loading daily ratios…" /> :
      error ? <p role="alert" className="text-sm text-muted">{error}</p> :
        data?.reason ? <p className="text-sm text-muted">{unavailableText(data.reason)}</p> :
          <ResearchChart title={`Daily ${metric.label}`} datasets={datasets} />}
    {missing.map(row => <p key={row.text} className="text-xs text-muted">{row.days} days without a value: {row.text}</p>)}
    <p className="text-xs text-muted">
      Each day pairs its close with the latest statements public before that close. Restated figures apply from the day they were filed.
    </p>
  </section>
}

function FinancialHistory({ id, data, cik, currency }: { id: string; data: CompanyResearch; cik: string; currency: string }) {
  const [section, setSection] = useState<Section>('Income statement')
  const [frequency, setFrequency] = useState<'annual' | 'quarterly'>('annual')
  const [chartMetric, setChartMetric] = useState('')
  const [showAll, setShowAll] = useState(false)
  const periods = data[frequency]
  const rows = periods.slice(-(showAll ? periods.length : 8)).reverse()
  const metrics = sections[section]
  const valuing = section === 'Valuation'
  const missing = valuing ? [...new Set(rows.flatMap(row => metrics.flatMap(metric => filingRatio(row, metric.key).reason ?? [])))] : []
  const datasets = useMemo(() => {
    const chosen = chartMetric ? [chartMetric] : featured[section]
    return metrics.filter(metric => chosen.includes(metric.key)).map(metric => {
      const unit = metric.unit === 'per share' ? `${currency}/share` : metric.unit ?? `${currency} bn`
      const scale = metric.unit ? 1 : 1e9
      return {
        kind: 'series' as const,
        meta: { id: `company:${metric.key}`, title: metric.label, source: valuing ? 'SEC and market archive' : 'SEC EDGAR',
          unit, frequency: 'irregular' as const, timeBasis: 'period' as const },
        time: periods.map(row => Date.parse(valuing ? row.filing_valuation?.date ?? row.end : row.end)),
        value: periods.map(row => {
          const value = valuing ? filingRatio(row, metric.key).value : row.metrics[metric.key]
          return typeof value === 'number' ? value / scale : null
        }),
      }
    })
  }, [chartMetric, currency, metrics, periods, section, valuing])

  return <ContentPanel title="Financial history" sources={[]} actions={
    <label className="flex items-center gap-2 text-xs text-muted">Frequency
      <select className={controls} value={frequency} onChange={event => {
        setFrequency(event.target.value === 'quarterly' ? 'quarterly' : 'annual')
        setShowAll(false)
      }}>
        <option value="annual">Annual</option><option value="quarterly">Quarterly</option>
      </select>
    </label>
  }>
    <div className="flex flex-wrap gap-2" role="group" aria-label="Financial history view">
      {tabs.map(tab => <button
        type="button"
        key={tab}
        aria-pressed={section === tab}
        className={`rounded-md border px-3 py-1.5 text-sm ${section === tab ? 'border-accent/50 bg-accent/10 text-accent-text' : 'border-edge text-muted hover:text-white'}`}
        onClick={() => {
          setSection(tab)
          setChartMetric('')
        }}
      >{tab}</button>)}
    </div>
    <div className="flex justify-end">
      <label className="flex items-center gap-2 text-xs text-muted">Chart
        <select className={controls} value={chartMetric} onChange={event => setChartMetric(event.target.value)}>
          <option value="">Featured metrics</option>
          {metrics.map(metric => <option key={metric.key} value={metric.key}>{metric.label}</option>)}
        </select>
      </label>
    </div>
    {valuing && <h3 className="text-sm font-medium text-white">Valuation at first close after filing</h3>}
    <ResearchChart title={section} datasets={datasets} />
    <div className="overflow-x-auto rounded-md border border-edge">
      <table className="w-full text-right text-xs" aria-label={section}>
        <thead className="bg-ink text-muted">
          <tr><th scope="col" className={`${tableCell} sticky left-0 bg-ink text-left`}>{section}</th>
            {rows.map(row => <th scope="col" key={row.end} className={tableCell}>
              <a className={link} href={filingUrl(cik, row.accession)} target="_blank" rel="noreferrer"
                title={`Original SEC filing ${row.filed}`}>{periodLabel(row)}</a>
              <span className="block font-normal">{row.end}</span>
              <span className="block font-normal">
                {valuing ? row.filing_valuation?.date ? `Close of ${row.filing_valuation.date}` : 'No valuation date' :
                  row.available_on ? `SEC values as filed through ${row.available_on}` : 'Value availability unverified'}
              </span>
            </th>)}</tr>
        </thead>
        <tbody className="divide-y divide-edge">
          {metrics.map(metric => <tr key={metric.key}>
            <th scope="row" className={`${tableCell} sticky left-0 z-[1] bg-panel text-left font-medium text-foreground`}>{metric.label}</th>
            {rows.map(row => {
              const ratio = valuing ? filingRatio(row, metric.key) : null
              return <td key={row.end} className={`${tableCell} font-mono`}
                title={ratio?.reason ?? statementNote(row, metric.key)}>
                {display(ratio ? ratio.value : row.metrics[metric.key], metric, currency)}{metric.key === 'eps' && row.estimated_eps ? '*' : ''}
              </td>
            })}
          </tr>)}
        </tbody>
      </table>
    </div>
    {periods.length > 8 && <button className={`${link} text-xs`} type="button" onClick={() => setShowAll(!showAll)}>
      {showAll ? 'Show the latest 8 periods' : `Show all ${periods.length} periods`}
    </button>}
    {valuing ? <>
      {missing.length > 0 && <ul className="list-disc space-y-1 pl-4 text-xs text-muted" aria-label="Why values are missing">
        {missing.map(reason => <li key={reason}>{reason}</li>)}
      </ul>}
      <p className="text-xs text-muted">
        Each column pairs the figures originally filed for the period with the first close after that filing.
        Earnings, sales, EBITDA and cash flow use the trailing 12 months. Enterprise value uses financial debt less cash and short-term investments.
        Dividend yield uses issuer payments over the preceding 365 days. Market cap uses the share count on the statement’s balance sheet or, if absent, its cover page.
      </p>
      <DailyValuation id={id} currency={currency} />
    </> : section === 'Profitability' ? <p className="text-xs text-muted">
      Returns use trailing 12-month profit and average balances versus the prior-year period. ROIC uses operating income after tax and
      average equity plus financial debt less cash and short-term investments.
    </p> : <p className="text-xs text-muted">
      Fiscal periods follow the issuer’s reporting calendar. Standalone quarters use differences in year-to-date amounts where needed.
      * Diluted EPS derived from inferred weighted shares. Financial debt excludes separately reported finance leases.
    </p>}
  </ContentPanel>
}

function CorporateActions({ data, currency }: { data: CompanyResearch; currency: string }) {
  const [showAll, setShowAll] = useState(false)
  const dividends = data.actions.filter(row => row.kind === 'dividend').reverse()
  const splits = data.actions.filter(row => row.kind === 'split').reverse()
  const datasets = useMemo<SeriesDataset[]>(() => {
    const amounts = new Map<number, number>()
    const today = new Date().toISOString().slice(0, 10)
    for (const action of data.actions) {
      if (action.kind !== 'dividend' || action.amount == null || action.date > today) continue
      const time = Date.parse(action.date)
      amounts.set(time, (amounts.get(time) ?? 0) + action.amount)
    }
    return [{ kind: 'series', meta: { id: 'company:dividends', title: 'Cash dividend per share', source: 'Issuer',
      unit: `${currency}/share`, frequency: 'irregular', timeBasis: 'period' },
      time: [...amounts.keys()], value: [...amounts.values()] }]
  }, [currency, data.actions])
  return <ContentPanel title="Dividends and stock splits" sources={[]} subtitle="Issuer-reported amounts per share, shown on their original split basis.">
    {data.actions.length === 0 && <p className="text-sm text-muted">Corporate actions have not been collected yet.</p>}
    {dividends.length > 0 && <>
      <ResearchChart title="Historical dividends" datasets={datasets} />
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs" aria-label="Dividends">
          <thead className="border-b border-edge text-muted">
            <tr>{['Payment date', 'Amount per share', 'Type', 'Declared', 'Ex-dividend date', 'Record date'].map(label =>
              <th key={label} scope="col" className={tableCell}>{label}</th>)}</tr>
          </thead>
          <tbody className="divide-y divide-edge">
            {dividends.slice(0, showAll ? dividends.length : 12).map(row =>
              <tr key={`${row.date}-${row.description}`}>
                <th scope="row" className={tableCell}><a className={link} href={row.source} target="_blank" rel="noreferrer">{row.date}</a></th>
                <td className={`${tableCell} font-mono`}>{display(row.amount, { key: 'amount', label: 'Dividend', unit: 'per share' }, currency)}</td>
                <td className={tableCell}>{row.description}</td><td className={tableCell}>{row.declared ?? '—'}</td>
                <td className={tableCell}>{row.ex_date ?? '—'}</td><td className={tableCell}>{row.record ?? '—'}</td>
              </tr>)}
          </tbody>
        </table>
      </div>
      {dividends.length > 12 && <button className={`${link} text-xs`} type="button" onClick={() => setShowAll(!showAll)}>
        {showAll ? 'Show the latest 12 dividends' : `Show all ${dividends.length} dividends`}
      </button>}
    </>}
    {splits.length > 0 && <div>
      <h3 className="mb-2 mt-4 text-sm font-medium text-white">Stock splits</h3>
      <ul className="flex flex-wrap gap-2">
        {splits.map(row => <li key={row.date}>
          <a className={`block rounded-md border border-edge px-3 py-2 text-xs ${link}`} href={row.source} target="_blank" rel="noreferrer">
            {row.date} · {row.ratio} <span className="text-muted">· {row.date_basis}</span>
          </a>
        </li>)}
      </ul>
    </div>}
  </ContentPanel>
}

export default function Company() {
  const { id = '' } = useParams()
  const [query, setQuery] = useSearchParams()
  const peers = query.get('tab') === 'peers'
  const ownership = query.get('tab') === 'ownership'
  const earnings = query.get('tab') === 'earnings'
  const financials = !earnings && !peers && !ownership
  const { data: local, loading, error } = useApi(signal => loadResearch(id, signal), [id])
  const [refreshed, setRefreshed] = useState<{ local: CompanyResearch; data?: CompanyResearch }>()
  const attempt = refreshed?.local === local ? refreshed : undefined
  const data = attempt?.data ?? local
  const priceUnavailable = Boolean(attempt && !attempt.data)
  useEffect(() => {
    if (!financials || !local?.price_refresh_needed || loading || local.profile?.symbol == null) return
    const controller = new AbortController()
    void refreshOverview(id, '1d', '', '7', controller.signal).then(result => {
      if (result.price_status === 'updated' && !controller.signal.aborted) {
        return loadResearch(id, controller.signal).then(data => {
          if (!controller.signal.aborted) setRefreshed({ local, data })
        })
      }
      if (result.price_status !== 'current' && !controller.signal.aborted) setRefreshed({ local })
    }).catch(() => {
      // Keep locally available research on provider failure.
      if (!controller.signal.aborted) setRefreshed({ local })
    })
    return () => controller.abort()
  }, [financials, id, local, loading])
  const profile = data?.profile
  if (loading) return <LoadingState label="Loading company research…" />
  if (error || !data || !profile) return <div className="space-y-3">
    <p role={error ? 'alert' : 'status'} className="text-sm text-muted">{error || 'Research data is unavailable for this listing.'}</p>
    <Link className={link} to="/equities/companies">Find a company</Link>
  </div>
  const { current } = data
  const source = providers[current.price_source as keyof typeof providers]
  return <>
    <PageHeader eyebrow="Equities · Company research" title={`${profile.symbol} · ${profile.name}`}
      subtitle={[profile.exchange, profile.country, profile.sector, profile.industry].filter(Boolean).join(' · ')}
      actions={<>
        <Link className={`text-sm ${link}`} to="/equities/companies">Find a company</Link>
        <Link className={`text-sm ${link}`} to={`/equities/instruments/${id}`}>Price chart</Link>
      </>} />
    <nav className="mb-4 flex flex-wrap gap-2" aria-label="Company research">
      <button type="button" className={controls} aria-pressed={financials} onClick={() => setQuery({})}>Company financials</button>
      <button type="button" className={controls} aria-pressed={earnings} onClick={() => setQuery({ tab: 'earnings' })}>Earnings</button>
      <button type="button" className={controls} aria-pressed={peers} onClick={() => setQuery({ tab: 'peers' })}>Peers &amp; Industry</button>
      <button type="button" className={controls} aria-pressed={ownership} onClick={() => setQuery({ tab: 'ownership' })}>Ownership &amp; Positioning</button>
    </nav>
    {earnings ? <CompanyEarnings
      key={id}
      id={id}
    /> : ownership ? <CompanyOwnership
      key={id}
      id={id}
    /> : peers ? <Peers
      key={id}
      id={id}
    /> : <div className="space-y-4">
      <ContentPanel title="Company overview" sources={[]} actions={<>
        {profile.investor_relations && <a
          className={`text-xs ${link}`}
          href={profile.investor_relations}
          target="_blank"
          rel="noreferrer"
        >Investor relations</a>}
        <a className={`text-xs ${link}`} href={`https://www.sec.gov/edgar/browse/?CIK=${profile.cik}`} target="_blank" rel="noreferrer">SEC filings</a>
      </>}>
        {profile.description && <p className="max-w-3xl text-sm text-foreground">{profile.description}</p>}
        <dl className="grid gap-px overflow-hidden rounded-lg border border-edge bg-edge grid-cols-2 sm:grid-cols-3 lg:grid-cols-5">
          {headline.map(metric => <div key={metric.key} className="bg-ink px-3 py-3">
            <dt className="text-xs text-muted">{metric.label}</dt>
            <dd className="mt-1 font-mono text-lg text-white">{display(current[metric.key], metric, profile.currency)}</dd>
          </div>)}
        </dl>
        <p className="text-xs text-muted">
          Fiscal data through {current.period_end ?? '—'}{current.price_date ? ` · ${source} price ${current.price_date}` : ' · No compatible recent price'}
          {data.collected_at ? ` · SEC refreshed ${data.collected_at.slice(0, 10)} UTC` : ''}
        </p>
        {priceUnavailable && <p className="text-xs text-muted" role="status">
          No newer close is available from the price providers right now. {current.price_date
            ? `Price ratios use the close of ${current.price_date}.` : 'Price ratios stay empty until one is.'}
        </p>}
      </ContentPanel>
      <FinancialHistory key={id} id={id} data={data} cik={profile.cik} currency={profile.currency} />
      <CorporateActions key={`actions-${id}`} data={data} currency={profile.currency} />
    </div>}
  </>
}
