import { useState, type FormEvent, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { button, field, link, panel } from './MarketCharts.tsx'
import { ResearchChart } from '../../components/ResearchChart.tsx'
import { loadOwnership, type OwnershipResult, type OwnershipRow } from './ownershipData.ts'

const path = '/equities/ownership'
const tabs = [
  ['holders', 'Institutional holdings'], ['portfolio', 'Institutional portfolios'],
  ['insiders', 'Insider transactions'], ['beneficial', 'Significant ownership'], ['short', 'Short interest'],
] as const
type Tab = typeof tabs[number][0]

const sources = {
  '13f': ['SEC Form 13F', 'https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets'],
  form4: ['SEC Form 4', 'https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets'],
  beneficial: [
    'SEC Schedules 13D/G',
    'https://www.sec.gov/submit-filings/filer-support-resources/how-do-i-guides/file-schedule-13d-schedule-13-g-corresponding-amendments'
  ],
  short: ['FINRA Consolidated Short Interest', 'https://otce.finra.org/otce/equityShortInterest'],
} as const

const shortNumber = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 2 })
const decimal = new Intl.NumberFormat('en-US', { maximumFractionDigits: 4 })
const whole = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })
type Cell = OwnershipRow[string]
const asText = (value: Cell) => typeof value === 'string' || typeof value === 'number' ? value : '—'
const count = (value: Cell) => typeof value === 'number' ? whole.format(value) : '—'
const money = (value: Cell) => typeof value === 'number' ? `$${shortNumber.format(value)}` : '—'
const percent = (value: Cell) => typeof value === 'number' ? `${decimal.format(value)}%` : '—'

function filing(cik: Cell, accession: Cell, label: Cell) {
  if (typeof cik !== 'number' || typeof accession !== 'string') return asText(label)
  return <a className={link} href={`https://www.sec.gov/Archives/edgar/data/${cik}/${accession.replaceAll('-', '')}/${accession}-index.html`}
    target="_blank" rel="noreferrer">{asText(label)}</a>
}

type Column = [label: string, value: (row: OwnershipRow) => ReactNode]
const column = (label: string, key: string, format: (value: Cell) => ReactNode = asText): Column =>
  [label, row => format(row[key])]

function Table({ label, columns, rows, empty = 'No reports match this selection.' }: {
  label: string; columns: Column[]; rows: OwnershipRow[]; empty?: string
}) {
  if (!rows.length) return <p className="text-sm text-muted">{empty}</p>
  return <div className="overflow-x-auto rounded-md border border-edge">
    <table aria-label={label} className="w-full text-left text-xs">
      <thead className="bg-ink text-muted"><tr>{columns.map(([title]) =>
        <th scope="col" className="whitespace-nowrap px-3 py-2" key={title}>{title}</th>)}</tr></thead>
      <tbody className="divide-y divide-edge">{rows.map((row, i) =>
        <tr key={String(row.accession ?? row.cusip ?? row.symbol ?? row.manager_cik ?? '') + ':' + i}>
          {columns.map(([title, value]) => <td className="px-3 py-2 text-foreground" key={title}>{value(row)}</td>)}
        </tr>)}</tbody>
    </table>
  </div>
}

function Results({ request, children }: {
  request: ReturnType<typeof useApi<OwnershipResult>>
  children: (data: OwnershipResult) => ReactNode
}) {
  if (request.error) return <p role="alert" className="text-sm text-rose-300">{request.error}</p>
  if (request.loading) return <LoadingState label="Loading ownership data…" />
  if (!request.data || request.data.pending) return <p className="text-sm text-muted">The first collection is pending.</p>
  return children(request.data)
}

function Pager({ page, total, onPage }: { page: number; total?: number; onPage: (page: number) => void }) {
  if ((total ?? 0) <= 50 && page === 1) return null
  return <div className="flex items-center gap-3 text-xs text-muted">
    <button className={button} type="button" disabled={page === 1} onClick={() => onPage(page - 1)}>Previous</button>
    <span>Page {page}{total ? ` of ${Math.ceil(total / 50)}` : ''}</span>
    <button className={button} type="button" disabled={page * 50 >= (total ?? 0)} onClick={() => onPage(page + 1)}>Next</button>
  </div>
}

function SearchBox({ label, initial = '', onSearch }: { label: string; initial?: string; onSearch: (q: string) => void }) {
  const [value, setValue] = useState(initial)
  function submit(event: FormEvent) {
    event.preventDefault()
    onSearch(value.trim())
  }
  return <form className="flex flex-wrap items-end gap-2" onSubmit={submit}>
    <label className="grid gap-1 text-xs text-muted">{label}
      <input className={field} type="search" maxLength={150} value={value} onChange={event => {
        setValue(event.target.value)
        if (!event.target.value) onSearch('')
      }} />
    </label>
    <button type="submit" className={button}>Search</button>
  </form>
}

function PeriodField({ label, values, value, onChange, blank }: {
  label: string; values: string[]; value?: string; onChange: (value: string) => void; blank?: string
}) {
  return <label className="grid gap-1 text-xs text-muted">{label}
    <select className={field} value={value ?? ''} onChange={event => onChange(event.target.value)}>
      {blank && <option value="">{blank}</option>}
      {values.map(day => <option value={day} key={day}>{day}</option>)}
    </select>
  </label>
}

const positionColumns: Column[] = [
  column('Reported shares / units', 'shares', count), column('Prior shares / units', 'prior_shares', count),
  column('Reported value (USD)', 'value_usd', money), column('Prior value (USD)', 'prior_value_usd', money),
  column('Change', 'change'),
]
const holderColumns: Column[] = [
  ['Manager', row => <Link className={link} to={`${path}?tab=portfolio&manager=${row.manager_cik}`}>{row.manager}</Link>],
  ...positionColumns,
  ['Filed', row => filing(row.manager_cik, row.accession, row.filed)],
  ['Prior filing', row => filing(row.manager_cik, row.prior_accession, row.prior_filed)],
]
const portfolioColumns: Column[] = [
  ['Security', row => <Link className={link} to={`${path}?tab=holders&cusip=${row.cusip}`}>{row.issuer}</Link>],
  column('CUSIP', 'cusip'), column('Class', 'security_class'),
  ['Type', row => ({ SH: 'Shares', PRN: 'Principal', CALL: 'Call', PUT: 'Put' })[String(row.instrument_type)] ?? row.instrument_type as string],
  column('Sector', 'sector'), ...positionColumns,
]

function Holdings({ id, cusip, manager }: { id?: string; cusip?: string; manager?: string }) {
  const [period, setPeriod] = useState('')
  const [compare, setCompare] = useState('')
  const [change, setChange] = useState('')
  const [page, setPage] = useState(1)
  const request = useApi(signal => loadOwnership({ view: manager ? 'portfolio' : 'holders', id: id ?? '',
    cusip: cusip ?? '', manager: manager ?? '', period, compare, change, page: String(page) }, signal),
  [id, cusip, manager, period, compare, change, page])
  return <Results request={request}>{data => {
    if (data.mapped === false) return <p className="text-sm text-muted">This listing has no verified 13F share-class mapping. <Link
      className={link}
      to={path}
    >Search SEC holdings by issuer or CUSIP.</Link></p>
    const report = data.reports?.find(row => row.period === data.period)
    return <>
      {report && <h3 className="font-semibold">{report.manager}</h3>}
      {data.security?.issuer && <h3 className="font-semibold">{data.security.issuer} <span className="text-xs text-muted">
        {data.security.security_class}
      </span></h3>}
      <div className="flex flex-wrap gap-3">
        <PeriodField label="Reporting period end" values={data.periods ?? []} value={data.period}
          onChange={value => {
            setPeriod(value)
            setCompare('')
            setPage(1)
          }} />
        <PeriodField label="Compare with period end" values={(data.periods ?? []).filter(day => day < (data.period ?? ''))}
          value={compare} blank={data.comparison && !compare ? `Default · ${data.comparison}` : 'Default comparison'}
          onChange={value => {
            setCompare(value)
            setPage(1)
          }} />
        <label className="grid gap-1 text-xs text-muted">Position change
          <select className={field} value={change} onChange={event => {
            setChange(event.target.value)
            setPage(1)
          }}>
            <option value="">All positions</option>
            {['New', 'Increased', 'Reduced', 'Exited', 'Unchanged'].map(value => <option key={value}>{value}</option>)}
          </select>
        </label>
      </div>
      {manager && report && <div className="grid gap-3 md:grid-cols-2">
        <div>
          <p className="text-sm">Reported long-share value <strong>{money(data.long_share_value)}</strong></p>
          <p className="text-sm">Top five share positions <strong>{percent(data.top_five_percent)}</strong></p>
          <ul className="mt-2 text-xs text-muted">{data.reports?.map(row => <li key={row.accession}>
            Period {row.period} · filed {filing(Number(manager), row.accession, row.filed)} · {row.report_type as string}
          </li>)}</ul>
        </div>
        <div>
          <h4 className="mb-1 text-sm font-semibold">Sector exposure by reported share value</h4>
          <Table
            label="Sector exposure"
            rows={data.sectors ?? []}
            columns={[
              column(
                'Sector',
                'sector'
              ),
              column(
                'Value',
                'value_usd',
                money
              ),
              column(
                'Share of reported value',
                'percent',
                percent
              )
            ]}
          />
        </div>
      </div>}
      <Table label={manager ? 'Manager portfolio' : 'Institutional holders'} rows={data.rows ?? []}
        columns={manager ? portfolioColumns : holderColumns} />
      <Pager page={page} total={data.total} onPage={setPage} />
      <p className="text-xs text-muted">13F shows holdings at quarter-end. Filings can arrive up to 45 days later and bulk releases follow their own schedule.
        Position changes use reported share counts and can reflect splits or changes in CUSIP. A change requires a holdings report in each selected period.</p>
    </>
  }}</Results>
}

function Institutional({ mode }: { mode: 'holders' | 'portfolio' }) {
  const [params, setParams] = useSearchParams()
  const manager = params.get('manager') ?? ''
  const cusip = params.get('cusip') ?? ''
  const [query, setQuery] = useState(mode === 'portfolio' ? 'Berkshire Hathaway' : '')
  const request = useApi(signal => loadOwnership({ view: mode === 'portfolio' ? 'managers' : 'securities', q: query }, signal), [mode, query])
  return <>
    <SearchBox label={mode === 'portfolio' ? 'Manager name or SEC CIK' : 'SEC issuer name or CUSIP'}
      initial={query} onSearch={setQuery} />
    {mode === 'holders' && !query && !cusip && <Link className={link} to={`${path}?tab=holders&cusip=037833100`}>View Apple’s institutional holders</Link>}
    {query && <Results request={request}>{data => <Table label="Search results" rows={data.rows ?? []}
      columns={mode === 'portfolio' ? [
        [
          'Manager',
          row => <button
            type="button"
            className={link}
            onClick={() => setParams({
              tab: mode,
              manager: String(row.manager_cik)
            })}
          >
            {row.manager}
          </button>
        ],
        column('CIK', 'manager_cik'),
        column('Latest reported period', 'period'),
        column('Periods', 'periods'),
      ] : [
        ['Issuer', row => <button type="button" className={link} onClick={() => setParams({ tab: mode, cusip: String(row.cusip) })}>{row.issuer}</button>],
        column('CUSIP', 'cusip'), column('Share class', 'security_class'),
      ]} />}</Results>}
    {(mode === 'portfolio' ? manager : cusip) && <Holdings key={manager || cusip} manager={mode === 'portfolio' ? manager : undefined}
      cusip={mode === 'holders' ? cusip : undefined} />}
  </>
}

const transactionLabels: Record<string, string> = {
  P: 'Purchase (market/private)', S: 'Sale (market/private)', A: 'Grant or award', M: 'Exercise or conversion',
  G: 'Gift', F: 'Tax or exercise payment', D: 'Disposition to issuer', J: 'Other', C: 'Conversion',
  X: 'Exercise', O: 'Out-of-the-money exercise', E: 'Short derivative expiration', H: 'Long derivative expiration',
  I: 'Discretionary plan transaction', L: 'Small acquisition', U: 'Change of control', W: 'Inheritance',
  Z: 'Voting trust', K: 'Equity swap', V: 'Voluntary early report',
}
const transactionColumns: Column[] = [
  column('Transaction date', 'transacted'),
  ['Filed', row => filing(row.issuer_cik, row.accession, row.filed)],
  ['Insider and role', row => row.owners?.map((owner, i) => <div key={i}>
    {owner.name}{[owner.relationship, owner.title, owner.other].filter(Boolean).map(part => ` · ${part}`)}
  </div>)],
  [
    'Type',
    row => `${transactionLabels[String(row.code)] ?? asText(row.code)}${row.derivative ? ' · derivative' : ''}${row.swap ? ' · swap' : ''}${row.form === '4/A' ? ' · amendment' : ''}`
  ],
  column('Venue evidence', 'venue_evidence'),
  column('Security', 'security'),
  column('Shares / units', 'shares', count),
  ['Price per unit', row => typeof row.price === 'number' ? decimal.format(row.price) : '—'],
  ['Reported / calculated value', row => typeof row.value === 'number' ? shortNumber.format(row.value) : '—'],
]
const filedValue = (value: Cell) => typeof value === 'number' ? shortNumber.format(value) : '—'
const insiderColumns: Column[] = [
  ['Issuer', row => <Link className={link} to={`${path}?tab=insiders&cik=${row.issuer_cik}`}>{row.symbol} · {row.issuer}</Link>],
  column('P-code value', 'purchases', filedValue), column('S-code value', 'sales', filedValue),
  column('Open-market purchase value¹', 'open_market_purchases', filedValue),
  column('Open-market sale value¹', 'open_market_sales', filedValue),
  column('Purchase lines', 'purchase_lines', count), column('Sale lines', 'sale_lines', count), column('Window ends', 'through'),
]
const insiderNote = 'SEC codes P and S cover open-market and private purchases and sales. Totals use original, non-derivative, non-swap Form 4 lines over the 90 days ending at the latest imported filing date. Values use as-filed transaction amounts. ¹ Includes only lines with an open-market reference in a linked price or share-count footnote.'

function Insiders({ id, cik }: { id?: string; cik?: string }) {
  const [search, setSearch] = useState('')
  const [code, setCode] = useState('')
  const [page, setPage] = useState(1)
  const detail = Boolean(id || cik)
  const request = useApi(signal => loadOwnership({ view: detail ? 'transactions' : 'insiders', id: id ?? '',
    cik: cik ?? '', q: search, code, page: String(page) }, signal), [detail, id, cik, search, code, page])
  return <>
    {detail ? <label className="grid w-fit gap-1 text-xs text-muted">Transaction code
      <select className={field} value={code} onChange={event => {
        setCode(event.target.value)
        setPage(1)
      }}>
        <option value="">All transaction types</option>
        {Object.entries(transactionLabels).map(([key, title]) => <option value={key} key={key}>{key} · {title}</option>)}
      </select>
    </label> : <SearchBox label="Issuer name or ticker" onSearch={value => {
      setSearch(value)
      setPage(1)
    }} />}
    <Results request={request}>{data => <>
      {detail && data.overview?.length ? <Table label="90-day insider activity" columns={insiderColumns} rows={data.overview} /> : null}
      <Table label={detail ? 'Form 4 transactions' : 'Largest purchases with open-market footnote evidence'} rows={data.rows ?? []}
        columns={detail ? transactionColumns : insiderColumns} empty="No Form 4 activity is available for this selection." />
      <Pager page={page} total={data.total} onPage={setPage} />
    </>}</Results>
    <p className="text-xs text-muted">{insiderNote}</p>
  </>
}

const beneficialColumns: Column[] = [
  column('Issuer', 'issuer'), column('Reporting person', 'owner_name'), column('Class', 'security'),
  column('Shares', 'shares', count), column('Reported ownership', 'percent', percent),
  ['Change (percentage points)', row => typeof row.change_points === 'number' ? decimal.format(row.change_points) : '—'],
  column('Event date', 'event_date'), column('Form', 'form'),
  ['Filed', row => <a className={link} href={`https://www.sec.gov/Archives/${row.filing_path}`}
    target="_blank" rel="noreferrer">{asText(row.filed)}</a>],
]

function Beneficial({ id }: { id?: string }) {
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(1)
  const request = useApi(signal => loadOwnership({ view: 'beneficial', id: id ?? '', q: search, page: String(page) }, signal),
    [id, search, page])
  return <>
    {!id && <SearchBox label="Issuer or reporting person" onSearch={value => {
      setSearch(value)
      setPage(1)
    }} />}
    <Results request={request}>{data => <>
      <Table label="Significant ownership filings" columns={beneficialColumns} rows={data.rows ?? []}
        empty="No structured Schedule 13D or 13G disclosures are available for this selection." />
      <Pager page={page} total={data.total} onPage={setPage} />
    </>}</Results>
    <p className="text-xs text-muted">Coverage is limited to mapped catalog issuers and structured filings. Joint filers may report overlapping holdings.
      Changes compare consecutive reports for the same reporting person and security class.</p>
  </>
}

const shortColumns: Column[] = [
  column('Symbol', 'symbol'), column('Issuer', 'issuer'), column('Market', 'market'), column('Settlement date', 'settlement'),
  column('Shares short', 'short_shares', count), column('Prior shares short', 'prior_shares', count),
  column('Change', 'change_percent', percent), column('Days to cover', 'days_to_cover', count),
]

function ShortInterest({ id }: { id?: string }) {
  const [search, setSearch] = useState('')
  const [period, setPeriod] = useState('')
  const [page, setPage] = useState(1)
  const request = useApi(signal => loadOwnership({ view: 'short', id: id ?? '', q: search, period, page: String(page) }, signal),
    [id, search, period, page])
  return <>
    {!id && <SearchBox label="Symbol or issuer" onSearch={value => {
      setSearch(value)
      setPage(1)
    }} />}
    <Results request={request}>{data => {
      const rows = data.rows ?? []
      const history = id ? [...rows].reverse() : []
      return <>
        {!id && <PeriodField label="Settlement date" values={data.periods ?? []} value={data.period}
          onChange={value => {
            setPeriod(value)
            setPage(1)
          }} />}
        {history.length > 1 && <ResearchChart title="Reported short interest" datasets={[{
          kind: 'series', meta: { id: 'short-interest', title: 'Shares short', source: sources.short[0],
            unit: 'shares', frequency: 'irregular', timeBasis: 'period' },
          time: history.map(row => Date.parse(row.settlement ?? '')), value: history.map(row => row.short_shares ?? null),
        }]} />}
        <Table label="Reported short interest" rows={rows} columns={shortColumns}
          empty="No FINRA short-interest observations are available for this selection." />
        <Pager page={page} total={data.total} onPage={setPage} />
      </>
    }}</Results>
    <p className="text-xs text-muted">FINRA reports open short positions twice monthly by settlement date, with a publication delay. Daily short-sale volume
      is a separate measure. A settlement-aligned float denominator is unavailable.</p>
  </>
}

export function CompanyOwnership({ id }: { id: string }) {
  const [tab, setTab] = useState<Tab>('insiders')
  return <section className={`${panel} space-y-4`} aria-label="Company ownership and positioning">
    <div className="flex flex-wrap gap-2">
      {tabs.filter(([key]) => key !== 'portfolio').map(([key, label]) => <button key={key} type="button"
        className={button} aria-pressed={tab === key} onClick={() => setTab(key)}>{label}</button>)}
    </div>
    {tab === 'insiders' && <Insiders id={id} />}
    {tab === 'holders' && <Holdings id={id} />}
    {tab === 'beneficial' && <Beneficial id={id} />}
    {tab === 'short' && <ShortInterest id={id} />}
  </section>
}

function Coverage() {
  const [open, setOpen] = useState(false)
  const request = useApi(signal => open ? loadOwnership({ view: 'coverage' }, signal) : Promise.resolve(null), [open])
  return <details className={panel} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer text-sm font-semibold">Sources and observed coverage</summary>
    {open && <Results request={request}>{data => <div className="mt-3 space-y-2 text-xs text-muted">
      {(data.coverage ?? []).map(row => <p key={row.dataset}>
        <a className={link} target="_blank" rel="noreferrer" href={sources[row.dataset][1]}>{sources[row.dataset][0]}</a>
        {row.latest ? ` · ${row.first} to ${row.latest} · ${count(row.entities)} ${row.dataset === '13f' ? 'managers' : row.dataset === 'short' ? 'symbols' : 'issuers'}` : ' · Collection pending'}
        {row.records != null && ` · ${count(row.records)} observations`}
        {row.filed_through && ` · filings through ${row.filed_through}`}
      </p>)}
      <p>{data.mapped_securities ?? 0} catalog share classes have 13F links. Market-wide quarter comparisons are available for periods with at least 1,000 base reports.</p>
    </div>}</Results>}
  </details>
}

export default function Ownership() {
  const [params] = useSearchParams()
  const tab = tabs.find(([key]) => key === params.get('tab'))?.[0] ?? 'holders'
  const cik = params.get('cik') ?? ''
  return <>
    <PageHeader eyebrow="Equities" title="Ownership & Positioning"
      subtitle="Research reported institutional holdings, insider trades, significant shareholders and short positions." />
    <nav aria-label="Ownership research" className="mb-4 flex flex-wrap gap-2">
      {tabs.map(([key, label]) => <Link key={key} to={`${path}?tab=${key}`} aria-current={tab === key ? 'page' : undefined}
        className={`${button} ${tab === key ? 'border-accent/50 text-accent-text' : ''}`}>{label}</Link>)}
    </nav>
    <div className="space-y-4">
      <section className={`${panel} space-y-4`} aria-label={tabs.find(([key]) => key === tab)?.[1]}>
        {tab === 'holders' || tab === 'portfolio' ? <Institutional key={tab} mode={tab} /> : null}
        {tab === 'insiders' && <>
          {cik && <Link
            className={link}
            to={`${path}?tab=insiders`}
          >Back to purchase rankings</Link>}
          <Insiders
            key={cik}
            cik={cik}
          />
        </>}
        {tab === 'beneficial' && <Beneficial />}
        {tab === 'short' && <ShortInterest />}
      </section>
      <Coverage />
    </div>
  </>
}
