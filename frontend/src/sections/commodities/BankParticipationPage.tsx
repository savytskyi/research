import { useState } from 'react'
import { ChartFrame } from '@savytskyi/charts/components/ChartFrame'
import { getJson } from '../../charts/data/adapters'
import { PageHeader } from '../../components/PageHeader'
import { TimeSeriesChart } from '../../components/TimeSeriesChart'
import { useApi } from '../../hooks/useApi'
import { formatValue } from '../../../shared/lib/format'
import type {
  BankExposure, BankGroup, BankInstrument, BankParticipation, BankReport, BankReportKind
} from '../../../shared/types/bankParticipation'
import type { TimePoint } from '../../../shared/types/data'

const cftc = 'https://www.cftc.gov/MarketReports/BankParticipationReports'
const selectClass = 'ml-2 rounded border border-edge bg-ink p-2 text-sm text-white'
const groupNames = { us: 'U.S. banks', non_us: 'Non-U.S. banks', total: 'All reporting banks' }
const instrumentNames = { futures: 'Futures', calls: 'Calls', puts: 'Puts' }
const sides = ['long', 'short', 'net'] as const
const labels = { long: 'Long', short: 'Short', net: 'Net' }
const colors = { long: '#67e8f9', short: '#fbbf24', net: '#a78bfa' }
const shareKeys = { long: 'longShare', short: 'shortShare', net: 'netShare' } as const

export default function BankParticipationPage({ metal }: { metal: 'gold' | 'silver' }) {
  const name = metal === 'gold' ? 'Gold' : 'Silver'
  const [kind, setKind] = useState<BankReportKind>('futures')
  const [optionType, setOptionType] = useState<'calls' | 'puts'>('calls')
  const [group, setGroup] = useState<BankGroup>('total')
  const [view, setView] = useState<'contracts' | '%'>('contracts')
  const [selectedDate, setSelectedDate] = useState('')
  const endpoint = `/api/commodities/${metal}/bank-participation`
  const result = useApi(signal => getJson<BankParticipation>(endpoint, signal), [endpoint])
  const reports = result.data?.[kind] ?? []
  const instrument = kind === 'futures' ? 'futures' : optionType
  const chartSeries = sides.map(side => ({
    key: view === '%' ? shareKeys[side] : side, name: labels[side], color: colors[side],
  }))
  const data = reports.flatMap<TimePoint>((report, index) => {
    const point = { date: report.date, ...report.groups[group]?.[instrument] }
    const previous = reports[index - 1]
    if (!previous) return [point]
    // A missing reporting month gets a gap on the calendar axis.
    const nextMonth = new Date(`${previous.date.slice(0, 7)}-01T00:00:00Z`)
    nextMonth.setUTCMonth(nextMonth.getUTCMonth() + 1)
    return nextMonth.toISOString().slice(0, 7) < report.date.slice(0, 7)
      ? [{ date: nextMonth.toISOString().slice(0, 10) }, point] : [point]
  })
  const coverage = reports.length
    ? `${reports.length} monthly observations · ${reports[0].date} to ${reports.at(-1)?.date}`
    : undefined
  const selectedIndex = reports.findIndex(report => report.date === selectedDate)
  const index = selectedIndex < 0 ? reports.length - 1 : selectedIndex
  const report = reports[index]
  const hasData = data.some(point => chartSeries.some(({ key }) => point[key] != null))

  return <div className="space-y-4">
    <PageHeader eyebrow={`Commodities · ${name} · Positioning`} title={`COMEX ${name.toLowerCase()} bank participation`}
      subtitle="Monthly CFTC positions held by reporting commercial banks." sources={['cftc_bank_participation']}
      dataThrough={reports.at(-1)?.date} />
    <div className="flex flex-wrap gap-3 text-sm text-muted">
      <label>Report
        <select className={selectClass} value={kind} onChange={event => {
          setKind(event.target.value as BankReportKind)
          setSelectedDate('')
        }}>
          <option value="futures">Futures</option>
          <option value="gross_options">Gross options</option>
        </select>
      </label>
      {kind === 'gross_options' && <label>Option type
        <select className={selectClass} value={optionType}
          onChange={event => setOptionType(event.target.value as typeof optionType)}>
          <option value="calls">Calls</option>
          <option value="puts">Puts</option>
        </select>
      </label>}
      <label>Bank group
        <select className={selectClass} value={group} onChange={event => setGroup(event.target.value as BankGroup)}>
          {Object.entries(groupNames).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
      </label>
      <label>Measure
        <select className={selectClass} value={view} onChange={event => setView(event.target.value as typeof view)}>
          <option value="contracts">Contracts</option>
          <option value="%">Share of open interest</option>
        </select>
      </label>
    </div>
    <ChartFrame title={`${instrumentNames[instrument]} · ${groupNames[group]}`} subtitle={coverage}
      status={result.loading ? 'loading' : result.error ? 'error' : 'ready'} error={result.error ?? undefined}
      empty={!hasData} emptyLabel={reports.length ? 'No values available for this selection.' : 'No retained reports for this selection.'}>
      <TimeSeriesChart data={data} series={chartSeries} unit={view} height={345} zeroLine showDots
        numericTimeAxis lineType="linear" />
    </ChartFrame>
    {report && !result.loading && !result.error && <section className="space-y-3 rounded-xl border border-edge bg-panel p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-sm font-semibold">Report details</h2>
        <label className="text-sm text-muted">Positions as of
          <select className={selectClass} value={report.date} onChange={event => setSelectedDate(event.target.value)}>
            {[...reports].reverse().map(item => <option value={item.date} key={item.date}>{item.date}</option>)}
          </select>
        </label>
      </div>
      <ReportDetails report={report} previous={reports[index - 1]} instrument={instrument} />
    </section>}
    <section className="space-y-2 text-xs leading-relaxed text-muted" aria-label="Bank Participation Report methodology">
      <p>The CFTC aggregates reportable positions of U.S. and non-U.S. commercial banks in markets with at least five reporting banks.
        These aggregates describe reported positions and provide no basis for identifying individual banks or their trading intentions.</p>
      <p>Net is long minus short. Gross options use contract counts before delta adjustment, with netting within calls or puts only.
        Each share uses open interest for the same market, report date and instrument. Where market open interest is unavailable, published side percentages are used when present.</p>
      <p>Blank, suppressed or unavailable values appear as gaps in the chart and dashes in the table. History shows the latest retained edition for each date.
        The issue’s scheduled publication and the collector’s first-seen time for the displayed edition are shown separately.</p>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-accent-text">
        <a className="underline" href={`${cftc}/index.htm`}>CFTC report archive</a>
        <a className="underline" href={`${cftc}/ReleaseSchedule/index.htm`}>CFTC release schedule</a>
        <a className="underline" href={`${cftc}/ExplanatoryNotes/index.htm`}>CFTC explanatory notes</a>
      </div>
    </section>
  </div>
}

function ReportDetails({ report, previous, instrument }: {
  report: BankReport; previous?: BankReport; instrument: BankInstrument
}) {
  const delta = (current: BankExposure | undefined, prior: BankExposure | undefined, side: typeof sides[number]) => {
    const value = current?.[side]
    const before = prior?.[side]
    return value != null && before != null ? value - before : null
  }
  return <>
    <dl className="flex flex-wrap gap-x-6 gap-y-2 text-xs">
      <div><dt className="text-muted">CFTC scheduled publication</dt><dd>{report.scheduledPublication ?? 'Unavailable'}</dd></div>
      <div><dt className="text-muted">Edition first seen (UTC)</dt><dd>{report.firstSeen ?? 'Unavailable'}</dd></div>
      <div><dt className="text-muted">{instrumentNames[instrument]} market open interest</dt>
        <dd>{contractCount(report.openInterest[instrument])}</dd></div>
      {report.sourceUrl && <div className="self-end"><a className="text-accent-text underline" href={report.sourceUrl}>Source report</a></div>}
    </dl>
    <div className="overflow-x-auto">
      <table className="w-full whitespace-nowrap text-left text-xs">
        <caption className="pb-2 text-left text-muted">
          {previous ? `Contract changes since the prior retained report (${previous.date})` : 'First retained observation'}
        </caption>
        <thead><tr>{['Bank group', 'Side', 'Contracts', 'Change', 'Share of open interest'].map(label =>
          <th key={label} scope="col" className="p-2 text-muted">{label}</th>)}</tr></thead>
        {(Object.entries(groupNames) as [BankGroup, string][]).map(([group, name]) => {
          const values = report.groups[group]?.[instrument]
          const prior = previous?.groups[group]?.[instrument]
          return <PositionRows key={group} name={name} values={values} changes={sides.map(side => delta(values, prior, side))} />
        })}
      </table>
    </div>
  </>
}

function PositionRows({ name, values, changes }: {
  name: string; values?: BankExposure; changes: (number | null)[]
}) {
  return <tbody>{sides.map((side, index) => <tr key={side} className={index === 0 ? 'border-t border-edge' : ''}>
    {index === 0 && <th rowSpan={sides.length} scope="rowgroup" className="p-2 align-top font-medium">{name}</th>}
    <td className="p-2">{labels[side]}</td>
    <td className="p-2">{contractCount(values?.[side], side === 'net')}</td>
    <td className="p-2">{contractCount(changes[index], true)}</td>
    <td className="p-2">{values?.[shareKeys[side]] == null ? '—' : formatValue(values[shareKeys[side]], '%', side === 'net')}</td>
  </tr>)}</tbody>
}

function contractCount(value: number | null | undefined, signed = false) {
  return value == null ? '—' : `${signed && value > 0 ? '+' : ''}${value.toLocaleString('en-US')}`
}
