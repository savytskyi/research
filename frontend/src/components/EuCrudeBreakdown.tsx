import { RowsChart, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { AVERAGE_COLOR, CURRENT_COLOR, PREVIOUS_YEAR_COLOR } from '../lib/usInventoryDetail'
import { formatMb } from '../lib/euCrude'
import { COMPONENT_COLORS, changeRows, componentStats, readingTitle, readings, seasonalRows } from '../lib/euBreakdown'
import type { EuBreakdownComponent, EuBreakdownReading, EuCrudeBreakdown } from '../../shared/types/inventoryIntel'
import { DataFreshness } from './DataFreshness'
import { ErrorState, LoadingState } from './LoadingState'
import { monthLabel } from '../../shared/lib/format'

// EU-27 crude oil: commercial vs EU emergency stocks.
// Both components are Eurostat-reported categories; they are never added together. Everything comes from
// /api/inventory-intel/eu_crude_breakdown.

const kt = (v: number | null | undefined) => v == null ? '—' : `${v < 0 ? '−' : v > 0 ? '+' : ''}${Math.abs(Math.round(v)).toLocaleString('en-US')}`

function Reading({ r }: { r: EuBreakdownReading }) {
  if (!r.available) return (
    <div className="rounded border border-edge bg-ink/30 px-3 py-2">
      <p className="text-[10px] font-semibold uppercase tracking-wider text-muted">{readingTitle(r)} · no reading</p>
      <p className="mt-0.5 text-[11px] text-subtle">{r.reason}</p>
    </div>
  )
  return (
    <div className="rounded border border-accent/30 bg-accent/5 px-3 py-2">
      <p className="text-[10px] font-semibold uppercase tracking-wider text-accent-text">{readingTitle(r)}</p>
      <p className="mt-0.5 text-[12px] font-semibold text-foreground">{r.headline}</p>
      <p className="text-[11px] text-subtle">{r.text}</p>
      {r.caveats?.map(c => <p key={c} className="mt-0.5 text-[11px] text-amber">{c}</p>)}
    </div>
  )
}

function Card({ data, c }: { data: EuCrudeBreakdown; c: EuBreakdownComponent }) {
  if (!c.available || !c.latest) return (
    <div className="rounded-lg border border-amber/40 bg-amber/5 p-3 text-[11px] text-amber">{c.label} unavailable: {c.reason}</div>
  )
  const { year, years, rows } = seasonalRows(data, c)
  const color = (y: number) => y === year ? CURRENT_COLOR : PREVIOUS_YEAR_COLOR
  return (
    <article className="min-w-0 rounded-lg border border-edge bg-ink/20" aria-label={`${c.label} crude stocks`}>
      <header className="border-b border-edge px-3 py-2">
        <h3 className="text-[12px] font-semibold text-foreground">
          {c.role !== 'total' ? <span
            aria-hidden
            className="mr-1.5 inline-block h-2 w-2 rounded-sm align-middle"
            style={{ background: COMPONENT_COLORS[c.role] }}
          /> : null}
          {c.label} <span className="font-normal text-muted">· {monthLabel(c.latest.period)}</span>
        </h3>
        <p className="text-[10px] text-muted" title={c.definition}>{c.short}</p>
      </header>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1.5 px-3 py-2 sm:grid-cols-3">
        {componentStats(data, c).map(s => (
          <div key={s.label} className="min-w-0">
            <dt className="text-[9px] font-semibold uppercase tracking-[0.1em] text-muted">{s.label}</dt>
            <dd className="font-mono text-[13px] font-semibold text-foreground">{s.value}</dd>
            {s.detail ? <dd className="text-[10px] leading-3.5 text-muted [overflow-wrap:anywhere]">{s.detail}</dd> : null}
          </div>
        ))}
      </dl>
      <figure className="px-1 pb-2">
        <figcaption className="sr-only">{c.label} EU-27 crude stocks by month, {years.join(' and ')}, against the {data.window}-year average and range</figcaption>
        <div className="h-36">
          <RowsChart
            rows={rows}
            height={'100%'}
            x={{ kind: 'category', value: 'label' }}
            domain={{ left: ['auto', 'auto'] }}
            legend={false}
            series={[
              {
                id: 'range',
                value: 'range',
                label: `${data.window}-yr range`,
                kind: 'area',
                fill: AVERAGE_COLOR,
                fillOpacity: 0.12,
              },
              { id: 'average', value: 'average', label: `${data.window}-yr avg`, color: AVERAGE_COLOR, width: 1.5 },
              ...years.map(y => ({
                id: `y${y}`,
                value: `y${y}`,
                label: String(y),
                color: color(y),
                width: y === year ? 2.25 : 1.5,
                dots: y === year ? { radius: 2, fill: color(y), width: 0 } : undefined,
              })),
            ]}
            tooltip={(row, label, entries) => (
              <ChartRowTooltip
                row={row}
                label={label}
                entries={entries}
                format={(v: unknown, name) => [
                  Array.isArray(v)
                    ? `${formatMb(v[0])} – ${formatMb(v[1])} mb`
                    : typeof v === 'number'
                      ? `${formatMb(v)} mb`
                      : '—',
                  String(name),
                ]}
              />
            )}
          />
        </div>
        <p className="px-2 text-[10px] text-muted">
          <span style={{ color: CURRENT_COLOR }}>━</span> {year} · <span style={{ color: PREVIOUS_YEAR_COLOR }}>━</span> {year - 1} · <span style={{ color: AVERAGE_COLOR }}>━</span> {data.window}-yr avg and range ({c.windows?.[String(data.window)]?.reference_years[0]}–{c.windows?.[String(data.window)]?.reference_years.at(-1)}) · history from {c.history_start}
        </p>
      </figure>
    </article>
  )
}

function ChangeChart({ data }: { data: EuCrudeBreakdown }) {
  const rows = changeRows(data.changes)
  if (!rows.length) return <p className="text-[11px] text-muted">No month has all three components complete together with the month before.</p>
  return (
    <figure className="space-y-1">
      <figcaption className="text-[11px] font-semibold text-foreground">Monthly change, commercial vs EU emergency (mb) <span className="font-normal text-muted">· aligned months only: all three series complete in the month and the month before; skipped months are omitted, not interpolated</span></figcaption>
      <div className="h-56">
        <RowsChart
          rows={rows}
          height={'100%'}
          x={{ kind: 'category', value: 'label' }}
          legend={false}
          references={[{ value: 0, color: 'rgb(var(--color-muted))', opacity: 0.6, label: '' }]}
          series={[
            { id: 'commercial', value: 'commercial', label: 'Commercial', kind: 'bar', color: COMPONENT_COLORS.commercial },
            { id: 'emergency', value: 'emergency', label: 'EU emergency', kind: 'bar', color: COMPONENT_COLORS.emergency },
            {
              id: 'total',
              value: 'total',
              label: 'Total',
              color: AVERAGE_COLOR,
              width: 0,
              dots: {
                radius: 2.5,
                fill: AVERAGE_COLOR,
                width: 0,
              },
            },
            {
              id: 'unreconciled',
              value: 'unreconciled',
              label: 'Unreconciled (reporting)',
              pointsOnly: true,
              legend: 'none' !== 'none',
            },
          ]}
          tooltip={(row, label, entries) => (
            <ChartRowTooltip
              row={row}
              label={label}
              entries={entries}
              format={(v: unknown, name) => [typeof v === 'number' ? `${formatMb(v, true)} mb` : '—', String(name)]}
              formatLabel={(_, p) => {
                const r = p?.[0]?.payload
                return r ? `${monthLabel(r.previous)} → ${monthLabel(r.period)}` : ''
              }}
            />
          )}
        />
      </div>
      <p className="text-[10px] text-muted">
        <span aria-hidden className="mr-1 inline-block h-2 w-2 rounded-sm align-middle" style={{ background: COMPONENT_COLORS.commercial }} />Commercial ·{' '}
        <span aria-hidden className="mr-1 inline-block h-2 w-2 rounded-sm align-middle" style={{ background: COMPONENT_COLORS.emergency }} />EU emergency ·{' '}
        <span aria-hidden className="mr-1 inline-block h-2 w-2 rounded-full align-middle" style={{ background: AVERAGE_COLOR }} />Total (reported, not the sum)
      </p>
    </figure>
  )
}

function Reconciliation({ data }: { data: EuCrudeBreakdown }) {
  const r = data.reconciliation.latest
  if (!r) return null
  const rows: Array<[string, number | null, string]> = [
    ['Total on national territory (reported)', r.total, 'STKCL_NAT'],
    ['− EU emergency (reported)', -r.emergency, 'STKCL_EUE_NAT'],
    ['− Commercial (reported)', -r.commercial, 'STKCL_EUE_NAT_CEO_DIR'],
    ['− Held for / destined to non-EU countries', r.non_eu == null ? null : -r.non_eu, '(C_OTH_OA − EUE_EU_OTH_OA) + (KFD − EUE_KFDEU)'],
    ['= Unreconciled (member reporting)', r.unreconciled, 'zero if every member follows the Table 5c formula']
  ]
  return (
    <details className="text-[11px] text-muted">
      <summary className="cursor-pointer font-semibold text-accent-text">Reconciliation with total stocks, {monthLabel(r.period)}: {r.unreconciled == null ? 'not available' : `${formatMb(
        r.unreconciled,
        true
      )} mb unreconciled`}</summary>
      <div className="mt-2 overflow-x-auto">
        <table className="w-full min-w-[28rem] tabular-nums">
          <tbody>{rows.map(([name, v, note]) => (
            <tr key={name} className="border-t border-edge/60">
              <th
                scope="row"
                className="px-2 py-0.5 text-left font-normal text-subtle"
              >
                {name}
                <span className="ml-2 font-mono text-[10px] text-muted">
                  {note}
                </span>
              </th>
              <td className="px-2 py-0.5 text-right font-mono text-foreground">{v == null ? '—' : `${formatMb(v, name.startsWith('='))} mb`}</td>
            </tr>))}</tbody>
        </table>
        {r.non_eu_reason ? <p className="mt-1">{r.non_eu_reason}</p> : null}
        {r.members.length ? <p className="mt-1">By member (kt): {r.members.map(m => `${m.name} ${kt(m.unreconciled_kt)}`).join(' · ')}. A negative value means that member's commercial plus emergency stocks exceed its total less non-EU stocks; for the
          Netherlands this is close to the stocks it holds for other member states, which appear in both its commercial and its emergency figure.</p> : null}
        <p className="mt-1">Checked {data.reconciliation.months_checked} complete months since {monthLabel(data.reconciliation.first_period)}: {data.reconciliation.months_exact} reconcile exactly at EU-27 level; the largest gap is {formatMb(data.reconciliation.largest_unreconciled_mb)} mb. The components are therefore shown side by side and never added up to stand in for the total.</p>
      </div>
    </details>
  )
}

function Body({ data }: { data: EuCrudeBreakdown }) {
  const byRole = Object.fromEntries(data.components.map(c => [c.role, c])) as Record<EuBreakdownComponent['role'], EuBreakdownComponent>
  const through = byRole.total?.latest?.period ?? byRole.emergency?.latest?.period
  return (
    <div className="space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-2 text-[10px] font-bold uppercase tracking-wide">
        <span className="rounded border border-accent/40 bg-accent/5 px-1.5 py-0.5 text-accent-text">EU-27 · crude oil only</span>
        <span className="rounded border border-edge px-1.5 py-0.5 text-muted">Monthly · end of month</span>
        <span className="rounded border border-edge px-1.5 py-0.5 text-muted" title={data.factor_source}>Million barrels · {data.barrels_per_tonne} bbl/t</span>
        <span className="rounded border border-edge px-1.5 py-0.5 text-muted">Physical stocks, not days of cover</span>
      </div>
      <div className="grid gap-2 md:grid-cols-2">{readings(data).map(r => <Reading key={r.kind} r={r} />)}</div>
      <div className="grid gap-3 xl:grid-cols-3">
        {(['commercial', 'emergency', 'total'] as const).map(role => byRole[role] ? <Card key={role} data={data} c={byRole[role]} /> : null)}
      </div>
      <ChangeChart data={data} />
      <Reconciliation data={data} />
      <DataFreshness sources={['eurostat']} dataThrough={through} />
      <div className="space-y-1 text-[10px] leading-4 text-muted">
        {data.components.map(c => <p key={c.role}><span className="font-semibold text-subtle">
          {c.label}
        </span> <span className="font-mono">({c.stk_flow}, {c.questionnaire})</span>. {c.definition}</p>)}
        <p><span className="font-semibold text-subtle">What is not used.</span> Holder categories (government, agency, company-held) are not used as a commercial/strategic split: obligated company
          stocks are emergency stocks, and stockholding agencies are not the only emergency holders. Emergency cover in days (Eurostat <span className="font-mono">nrg_stk_oem</span>) covers all products in crude-equivalent days after the Directive's deductions and is not a physical crude level.
          Refined products are never included. Eurostat publishes no refinery-held crude series.</p>
        <p><span className="font-semibold text-subtle">Readings.</span> Made only when commercial and emergency stocks share the same latest month, the comparison month is complete for both and the data are at most {data.stale_after_months} months old. A change within ±{data.stable_mb} mb counts as stable. A reading is withheld when the reporting inconsistency over the period is at least as large as both component changes.</p>
      </div>
    </div>
  )
}

/** EU-27 commercial vs emergency crude stocks. Not shown point in time (Eurostat publishes no vintages). */
export function EuCrudeBreakdownPanel({ asOf }: { asOf: string | null }) {
  const result = useApi(signal => asOf ? Promise.resolve(null) : api.euCrudeBreakdown(signal), [asOf])
  return (
    <section id="eu-crude-breakdown" className="min-w-0 rounded-xl border border-edge bg-panel">
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-edge px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">EU-27 crude: commercial vs emergency stocks</h2>
        <span className="text-[11px] text-muted">Eurostat, Directive 2009/119/EC categories · monthly · million barrels</span>
      </div>
      {asOf ? <p className="p-4 text-[11px] text-muted">Not available in the point-in-time view: Eurostat keeps only the latest dataset version and publishes no release times. Clear “As of” to see it.</p>
        : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
        : !result.data ? <LoadingState label="Splitting EU crude stocks into commercial and emergency…" /> : <Body data={result.data} />}
    </section>
  )
}
