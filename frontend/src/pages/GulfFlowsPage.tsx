import { CompactSegmented } from '../components/Controls'
import { Chip } from '../components/Chip'
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { RowsChart, parseChartDash, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { compactNumber, formatDate } from '../../shared/lib/format'
import { PageHeader } from '../components/PageHeader'
import { StatsStrip, type StatItem } from '../components/StatsStrip'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { color, FlowChart, FreshnessChips, HormuzAisWarning, metricValue, pctText, ReadingTable, shortRange, signedValue } from '../components/GulfShipping'
import {
  addDays, collectorUpdatedAt, flagFor, GAP_SUFFIX, GROUP, HORMUZ, METRIC_LABEL, pctOfNormal, reading, splitAtGap, type BaselineId, type ChokepointMetric, type GulfShippingResponse,
  type PortMetric, type SaudiCrossCheck, type ShippingEntity
} from '../../shared/lib/gulfShipping'

// Hormuz & Gulf Oil Flows: one page for chokepoint transits, Gulf crude terminals, the Yanbu and Fujairah bypass
// outlets, their combined loading activity and the Yanbu data-quality cross-check. Consolidates the former Market
// Pulse sub-section (branch gulf-shipping-normalized) and the /gulf-flows proxy page (branch hormuz-oil-flows).
// Arithmetic: lib/gulfShipping.ts; data: /api/hormuz/shipping.

type Range = '1y' | '2y' | 'all'
const DEFAULT_PORTS = [GROUP.gulf, GROUP.yanbu, GROUP.fujairah]

function Section({ id, title, subtitle, actions, children }: {
  id: string;
  title: string;
  subtitle: string;
  actions?: React.ReactNode;
  children: React.ReactNode
}) {
  return (
    <section id={id} className="min-w-0 space-y-3 rounded-xl border border-edge bg-panel/40 p-4 print:break-inside-avoid">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="max-w-3xl">
          <h2 className="text-base font-bold text-foreground">{title}</h2>
          <p className="text-[11px] leading-4 text-muted">{subtitle}</p>
        </div>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
      {children}
    </section>
  )
}

function summaryStats(data: GulfShippingResponse, baseline: BaselineId): StatItem[] {
  const find = (kind: 'chokepoints' | 'ports', id: string) => data[kind].find(e => e.id === id)
  const item = (label: string, e: ShippingEntity | undefined, metric: 'tanker' | 'calls' | 'loading', detail: (pct: string, mean: string, normal: string) => string): StatItem => {
    const r = e ? reading(e, metric, baseline) : null
    return {
      label,
      value: pctText(r?.pct),
      tone: r?.pct == null ? 'neutral' : r.pct < 50 ? 'negative' : 'neutral',
      detail: r ? detail(
        pctText(r.pct),
        metricValue(
          r.mean7,
          metric
        ),
        metricValue(
          r.baseline?.mean,
          metric
        )
      ) + (r.provisional ? ' · provisional' : '') + gapNote(
        e,
        r.date
      ) : 'No complete 7-day mean'
    }
  }
  const gapNote = (e: ShippingEntity | undefined, date: string) => {
    const f = e ? flagFor(data.flags, e.id, date) : null
    return !f ? '' : f.kind === 'ais_undercoverage_suspected' ? ' · ⚠ AIS undercoverage suspected: dark transits not observed, not a flow %' : f.inherited ? ' · ⚠ may be understated (Yanbu AIS gap suspected)' : ' · ⚠ AIS gap suspected, not a confirmed stop'
  }
  const yanbu = find('ports', GROUP.yanbu), fujairah = find('ports', GROUP.fujairah)
  const inc = (e: ShippingEntity | undefined, label: string): StatItem => {
    const r = e ? reading(e, 'calls', baseline) : null
    return {
      label,
      value: r?.incremental == null ? '—' : `${signedValue(
        r.incremental,
        'calls'
      )}/day`,
      tone: r?.incremental != null && r.incremental < 0 ? 'negative' : 'positive',
      detail: r ? `tanker calls vs normal ${metricValue(
        r.baseline?.mean,
        'calls'
      )}/day${gapNote(
        e,
        r.date
      )}` : 'No complete 7-day mean'
    }
  }
  return [
    item('Hormuz AIS-visible tanker transits', find('chokepoints', HORMUZ), 'tanker', (_, m, n) => `${m}/day vs ${n} normal · both directions`),
    item('Gulf crude terminals', find('ports', GROUP.gulf), 'calls', (_, m, n) => `${m} tanker calls/day vs ${n}`),
    item('Combined Gulf + Yanbu', find('ports', GROUP.combined), 'calls', (_, m, n) => `${m} tanker calls/day vs ${n} · activity, not exports`),
    item(
      'Combined est. cargo loaded (modelled t)',
      find(
        'ports',
        GROUP.combined
      ),
      'loading',
      (_, m, n) => `${m}/day vs ${n} · PortWatch estimate, not barrels`
    ),
    inc(yanbu, 'Yanbu incremental'),
    inc(fujairah, 'Fujairah incremental')
  ]
}

/** One entity, two metrics (tanker calls and modelled loading t) as % of normal. */
function combinedRows(e: ShippingEntity | undefined, baseline: BaselineId, from: string) {
  if (!e) return []
  const bCalls = e.baselines[baseline]?.calls, bLoad = e.baselines[baseline]?.loading
  return e.points.filter(p => p.date >= from).map(p => ({
    date: p.date, provisional: p.provisional,
    calls: pctOfNormal(typeof p.calls_7d === 'number' ? p.calls_7d : null, bCalls),
    loading: pctOfNormal(typeof p.loading_7d === 'number' ? p.loading_7d : null, bLoad)
  }))
}

function YanbuCoverageChart({ e, from, since }: { e: ShippingEntity | undefined; from: string; since: string | null }) {
  const rows = useMemo(
    () => splitAtGap(
      (e?.points ?? []).filter(p => p.date >= from).map(p => ({
        date: p.date,
        calls: p.calls_7d ?? null,
        all: p.all_calls_7d ?? null
      })),
      [
        'calls',
        'all'
      ],
      since
    ),
    [
      e,
      from,
      since
    ]
  )
  return (
    <div className="h-48">
      <RowsChart
        rows={rows}
        height={'100%'}
        x={{ kind: 'category', value: 'date', tick: d => `${String(d).slice(5, 7)}/${String(d).slice(2, 4)}` }}
        legend={true}
        series={[
          { id: 'all', value: 'all', label: 'All-vessel calls, 7-day/day', color: '#94a3b8' },
          { id: 'calls', value: 'calls', label: 'Tanker calls, 7-day/day', color: color(GROUP.yanbu), width: 2 },
          ...(since
            ? [
                {
                  id: `all${GAP_SUFFIX}`,
                  value: `all${GAP_SUFFIX}`,
                  label: 'All-vessel calls · AIS gap suspected',
                  color: '#94a3b8',
                  dash: parseChartDash('5 4'),
                  legend: 'none' !== 'none',
                },
              ]
            : []),
          ...(since
            ? [
                {
                  id: `calls${GAP_SUFFIX}`,
                  value: `calls${GAP_SUFFIX}`,
                  label: 'Tanker calls · AIS gap suspected',
                  color: color(GROUP.yanbu),
                  width: 2,
                  dash: parseChartDash('5 4'),
                  legend: 'none' !== 'none',
                },
              ]
            : []),
        ]}
        tooltip={(row, label, entries) => (
          <ChartRowTooltip
            row={row}
            label={label}
            entries={entries}
            format={(v, n) => [typeof v === 'number' ? v.toFixed(2) : 'no data', String(n)]}
            formatLabel={v => formatDate(String(v))}
          />
        )}
      />
    </div>
  )
}

const kt = (v: number | null) => v == null ? '—' : `${compactNumber(v)} t`
function CrossCheckTable({ check }: { check: SaudiCrossCheck }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[640px] text-[11px]">
        <thead><tr className="border-b border-edge text-left text-[10px] uppercase tracking-wide text-muted">
          <th className="py-1 pr-2 font-semibold">Month</th>
          <th className="pr-2 text-right font-semibold" title="Ras Tanura + Juaymah, PortWatch modelled tanker loading, mean t/day">PW Saudi Gulf t/day</th>
          <th className="pr-2 text-right font-semibold" title="Yanbu King Fahd + Yanbu city, PortWatch modelled tanker loading, mean t/day">PW Yanbu t/day</th>
          <th className="pr-2 text-right font-semibold">PW Saudi % normal</th>
          <th
            className="pr-2 text-right font-semibold"
            title="JODI World Database, Saudi Arabia crude oil total exports, kb/d (exporter-reported)"
          >JODI exports kb/d</th>
          <th className="pr-2 text-right font-semibold">JODI % normal</th>
          <th
            className="pr-2 text-right font-semibold"
            title={`Crude imports from Saudi Arabia reported by: ${check.panel.join(', ')} (customs; tonnes per month)`}
          >Partner imports t</th>
          <th className="text-right font-semibold">Partner % normal</th>
        </tr></thead>
        <tbody>{check.months.map(m => {
          const flag = m.pwPct != null && m.jodiPct != null && m.pwPct < 25 && m.jodiPct >= 50
          return (
            <tr key={m.month} className={`border-b border-edge/40 ${flag ? 'bg-amber/5' : ''}`}>
              <td className="whitespace-nowrap py-1 pr-2 font-mono text-foreground">{m.month}</td>
              <td className="pr-2 text-right font-mono">{kt(m.saudiGulfT)}</td>
              <td className="pr-2 text-right font-mono">{kt(m.yanbuT)}</td>
              <td className={`pr-2 text-right font-mono font-semibold ${flag ? 'text-amber' : 'text-foreground'}`}>{pctText(m.pwPct)}</td>
              <td className="pr-2 text-right font-mono">{m.jodiKbd == null ? '—' : m.jodiKbd.toFixed(0)}</td>
              <td className="pr-2 text-right font-mono text-foreground">{pctText(m.jodiPct)}</td>
              <td className="pr-2 text-right font-mono">{kt(m.partnerT)}</td>
              <td className="text-right font-mono text-foreground">{pctText(m.partnerPct)}</td>
            </tr>
          )
        })}</tbody>
      </table>
    </div>
  )
}

function Definitions({ data }: { data: GulfShippingResponse }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[560px] text-[11px]">
        <thead><tr className="border-b border-edge text-left text-[10px] uppercase tracking-wide text-muted">
          <th className="py-1 pr-2 font-semibold">Group</th><th className="pr-2 font-semibold">PortWatch members</th><th className="font-semibold">Note</th>
        </tr></thead>
        <tbody>
          {data.chokepoints.map(e => <tr
            key={e.id}
            className="border-b border-edge/40"
          >
            <td className="py-1 pr-2 text-foreground">
              {e.label}
            </td>
            <td className="pr-2 font-mono text-muted">
              {e.id}
            </td>
            <td className="text-muted">Transits, both directions; no direction or origin in PortWatch.</td>
          </tr>)}
          {data.ports.map(e => <tr
            key={e.id}
            className="border-b border-edge/40"
          >
            <td className="py-1 pr-2 text-foreground">
              {e.label}
            </td>
            <td className="pr-2 text-subtle">
              {e.members.map(m => m.name).join(', ')}
            </td>
            <td className="text-muted">
              {e.note}
            </td>
          </tr>)}
        </tbody>
      </table>
    </div>
  )
}

export function GulfFlowsPage() {
  const result = useApi(signal => api.hormuzShipping('full', signal), [])
  const [baseline, setBaseline] = useState<BaselineId>('pre_hormuz')
  const [range, setRange] = useState<Range>('1y')
  const [chokeMetric, setChokeMetric] = useState<ChokepointMetric>('tanker')
  const [portMetric, setPortMetric] = useState<PortMetric>('calls')
  const [bypassMetric, setBypassMetric] = useState<'calls' | 'loading'>('calls')
  const [selected, setSelected] = useState(() => new Set<string>(DEFAULT_PORTS))
  const data = result.data
  // "Updated" = PortWatch collector's last successful run (never the publisher's source-edit time); omitted when unknown.
  const header = <PageHeader
    sources={[
      'portwatch',
      'jodi',
      'comtrade',
      'eurostat'
    ]}
    dataThrough={data?.datasets.ports.lastDate || undefined}
    updated={collectorUpdatedAt(data)}
    eyebrow="IMF PortWatch AIS · vessel counts and modelled tonnes"
    title="HORMUZ & GULF OIL FLOWS"
    subtitle="Chokepoint transits, Gulf crude terminals and the Yanbu and Fujairah bypass outlets against their pre-disruption normal. Counts and modelled tonnes describe shipping activity; they are not barrels and not customs exports."
  />
  if (result.error) return <div className="space-y-5">{header}<ErrorState message={result.error} /></div>
  if (!data) return <div className="space-y-5">{header}<LoadingState label="Loading PortWatch chokepoints and Gulf terminals…" /></div>
  if (data.error) return <div className="space-y-5">{header}<ErrorState message={`PortWatch: ${data.error}`} /></div>
  const last = data.datasets.chokepoints.lastDate
  const from = range === 'all' ? '2023-01-01' : addDays(last, range === '1y' ? -365 : -730)
  const win = data.windows.find(w => w.id === baseline)
  const toggle = (id: string) => setSelected(prev => {
    const next = new Set(prev)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    return next
  })
  const byId = (id: string) => data.ports.find(p => p.id === id)
  const bypass = [byId(GROUP.yanbu), byId(GROUP.fujairah)].filter((e): e is ShippingEntity => !!e)
  const combined = byId(GROUP.combined)
  const yanbu = byId(GROUP.yanbu)
  const check = data.crossCheck
  const combinedFlag = combined ? flagFor(data.flags, combined.id) : null
  const yanbuFlag = yanbu ? flagFor(data.flags, yanbu.id) : null
  const controls = <>
    <span className="text-[11px] text-muted">Normal =</span>
    <CompactSegmented variant="outline" wrap
      label="Baseline"
      value={baseline}
      onChange={setBaseline}
      options={data.windows.map(w => [
        w.id,
        `${w.label} (${shortRange(
          w.from,
          w.to
        )})`
      ] as [BaselineId, string])}
    />
    <CompactSegmented variant="outline" wrap label="Range" value={range} onChange={setRange} options={[['1y', '1Y'], ['2y', '2Y'], ['all', 'Since 2023']]} />
  </>
  return (
    <div className="space-y-5">
      {header}
      <div className="flex flex-wrap items-center gap-2">{controls}<FreshnessChips data={data} now={Date.now()} /></div>
      <p className="text-[11px] text-muted">
        {win ? <>Normal is the daily mean over the 365 days before PortWatch event <b className="text-subtle">
          {win.event}
        </b> ({formatDate(win.from)}–{formatDate(win.to)}); it needs 90% of those days observed. </> : <span className="text-amber">PortWatch disruption event missing: no baseline. </span>}
        All lines are 7-day means, blank unless all 7 days are observed. Shaded: provisional days.
      </p>
      <StatsStrip items={summaryStats(data, baseline)} />
      <HormuzAisWarning data={data} />

      <Section
        id="chokepoints"
        title="Chokepoint transits"
        subtitle="Hormuz, Bab el-Mandeb and Suez. Transits have no direction in PortWatch and the same voyage can cross several chokepoints: never add them. Capacity is PortWatch's modelled transiting tanker tonnage, both directions."
        actions={<CompactSegmented variant="outline" wrap
          label="Chokepoint metric"
          value={chokeMetric}
          onChange={setChokeMetric}
          options={[
            [
              'tanker',
              'Tankers'
            ],
            [
              'all',
              'All vessels'
            ],
            [
              'capacity',
              'Tanker capacity t'
            ]
          ]}
        />}
      >
        <p className="text-[11px] font-semibold text-subtle">{METRIC_LABEL[chokeMetric]} · 7-day mean as % of normal</p>
        <FlowChart entities={data.chokepoints} metric={chokeMetric} baseline={baseline} from={from} data={data} />
        <ReadingTable entities={data.chokepoints} metric={chokeMetric} baseline={baseline} data={data} />
      </Section>

      <Section
        id="terminals"
        title="Gulf crude terminals and bypass outlets"
        subtitle="Tanker port calls, modelled loading tonnes (outbound) or inbound tanker activity (modelled import tonnes; it does not identify ballast or empty arrivals). Tick rows to chart them. Groups sum monitored terminals and are blank on any day a member is missing."
        actions={<CompactSegmented variant="outline" wrap
          label="Port metric"
          value={portMetric}
          onChange={setPortMetric}
          options={[
            [
              'calls',
              'Tanker calls'
            ],
            [
              'loading',
              'Est. cargo loaded t'
            ],
            [
              'inbound',
              'Inbound tanker t'
            ],
            [
              'all_calls',
              'All-vessel calls'
            ]
          ]}
        />}
      >
        <p className="text-[11px] font-semibold text-subtle">{METRIC_LABEL[portMetric]} · 7-day mean as % of normal</p>
        <FlowChart entities={data.ports.filter(p => selected.has(p.id))} metric={portMetric} baseline={baseline} from={from} data={data} />
        <ReadingTable entities={data.ports} metric={portMetric} baseline={baseline} data={data} selected={selected} onToggle={toggle} incremental />
      </Section>

      <div className="grid gap-5 xl:grid-cols-2">
        <Section
          id="bypass"
          title="Bypass outlets: incremental activity vs normal"
          subtitle="Yanbu (East-West pipeline) and Fujairah (ADCOP) 7-day mean minus their own normal. Above zero = more activity than the baseline year. Fujairah is mostly a product and bunkering hub, so its tonnes are not crude."
          actions={<CompactSegmented variant="outline" wrap
            label="Bypass metric"
            value={bypassMetric}
            onChange={setBypassMetric}
            options={[
              [
                'calls',
                'Tanker calls/day'
              ],
              [
                'loading',
                'Loading t/day'
              ]
            ]}
          />}
        >
          <FlowChart entities={bypass} metric={bypassMetric} baseline={baseline} from={from} data={data} mode="incremental" />
          <ReadingTable entities={bypass} metric={bypassMetric} baseline={baseline} data={data} incremental />
        </Section>
        <Section
          id="combined"
          title="Combined loading activity · Gulf terminals + Yanbu"
          subtitle={`Strict sum of ${combined?.members.length ?? 12} terminals that share no member: the ${byId(GROUP.gulf)?.members.length ?? 10} Persian Gulf crude export terminals plus Yanbu. Fujairah and mixed ports are excluded. An activity index, not exports or barrels.`}
        >
          {combinedFlag ? <p className="rounded border border-amber/40 bg-amber/5 px-2 py-1 text-[11px] leading-4 text-amber" title={combinedFlag.detail}>
            <b>Combined activity may be understated</b> from ~{formatDate(combinedFlag.since)}: it includes Yanbu, where an AIS coverage gap is suspected (see the cross-check below). Values as published, not
              adjusted; the affected stretch is dashed.
          </p> : null}
          <FlowChart
            entities={combined ? [combined] : []}
            metric="calls"
            baseline={baseline}
            from={from}
            data={data}
            series={{
              rows: combinedRows(
                combined,
                baseline,
                from
              ),
              lines: [
                {
                  key: 'calls',
                  name: 'Tanker calls',
                  color: '#f8fafc'
                },
                {
                  key: 'loading',
                  name: 'Modelled loading t',
                  color: '#f5b942'
                }
              ]
            }}
          />
          {combined ? <ReadingTable entities={[combined]} metric="loading" baseline={baseline} data={data} incremental /> : null}
        </Section>
      </div>

      <Section
        id="yanbu-quality"
        title="Yanbu since August: AIS gap or stopped loadings?"
        subtitle="PortWatch shows Yanbu near zero for every vessel class. Independent monthly statistics (already collected) say whether Saudi crude kept moving. Each series is shown as % of its own pre-Hormuz-year monthly mean, so no barrel conversion is needed."
      >
        <div className="flex flex-wrap items-center gap-2">
          {check ? <Chip
            label={check.status === 'ais_gap_suspected' ? 'AIS coverage gap suspected · not a confirmed stop' : check.status === 'consistent' ? 'PortWatch consistent with JODI' : 'Cross-check: insufficient data'}
            tone={check.status === 'consistent' ? 'outline' : 'outline-warning'}
          /> : null}
          {yanbu?.coverage.silentSince ? <Chip
            label={`All vessel classes near zero since ~${formatDate(yanbu.coverage.silentSince)}`}
            tone="outline-warning"
            title="28-day all-vessel call rate under 15% of normal."
          /> : null}
          {data.crossCheckError ? <Chip label={`Cross-check unavailable: ${data.crossCheckError}`} tone="outline-warning" /> : null}
        </div>
        {check ? <p className="text-[12px] leading-5 text-subtle">{check.detail}</p> : null}
        <div className="grid gap-4 xl:grid-cols-[2fr_3fr]">
          <div className="min-w-0 space-y-1">
            <p className="text-[11px] font-semibold text-subtle">Yanbu calls per day (7-day mean), tankers vs all vessel classes</p>
            <YanbuCoverageChart e={yanbu} from={from} since={yanbuFlag?.since ?? null} />
          </div>
          {check ? <div className="min-w-0 space-y-1">
            <p className="text-[11px] font-semibold text-subtle">Saudi Arabia, monthly: PortWatch loading vs JODI exports vs partner-reported imports</p>
            <CrossCheckTable check={check} />
            <p className="text-[10px] leading-4 text-muted">PW = PortWatch, months with any unobserved day are blank. Partner panel: {check.panel.join(', ') || 'none'} (reporters present in every month; EU members inside the EU-27 aggregate dropped). JODI and customs lag 2–3 months,
              so recent months have PortWatch only.</p>
          </div> : null}
        </div>
        <p className="text-[10px] uppercase tracking-wide text-muted">Review of 13 Nov 2026 (PortWatch to 6 Nov, JODI and customs to Aug 2026); the status chip above updates with the data.</p>
        <ul className="list-disc space-y-1 pl-5 text-[11px] leading-4 text-muted">
          <li><b className="text-subtle">Points to an AIS coverage problem:</b> tankers and dry-bulk/general-cargo calls at both Yanbu ports dropped to zero on the same day in late July; JODI Saudi
            exports and partner imports from Saudi Arabia rose in August while PortWatch Saudi loading fell to a few %
            of normal; Hormuz was still near closed, so those cargoes had no other main outlet; Suez tanker transits stayed at normal.</li>
          <li><b className="text-subtle">Not ruled out:</b> part of August's partner imports may be from storage outside Saudi Arabia, or from July loadings still at sea.
            JODI/customs end in August; September onward is PortWatch only and stays unconfirmed.</li>
          <li><b className="text-subtle">Treatment here:</b> Yanbu values are shown as published, never replaced or zero-filled, and flagged. Combined Gulf + Yanbu activity
            understates true loading while the gap lasts.</li>
        </ul>
      </Section>

      <Section
        id="definitions"
        title="Terminal definitions"
        subtitle="One definition for every chart, table and the Market Pulse summary. Membership follows config/portwatch_global.json role and region fields."
      >
        <Definitions data={data} />
      </Section>

      <Section id="method" title="Method and limitations" subtitle="What these series can and cannot say.">
        <ul className="list-disc space-y-1 pl-5 text-[11px] leading-4 text-muted">
          <li>Source: IMF PortWatch daily chokepoint and port data ({data.attribution}). Tanker = crude, product, chemical and gas carriers together.</li>
          <li>Loading and inbound tonnes are PortWatch's modelled payload change from AIS draught and deadweight. They are an
            activity index, not customs exports, not crude-only, and are never converted to barrels here.</li>
          <li>Missing days are blank everywhere: 7-day means need all 7 days, group sums need every member, months need every day,
            baselines need 90% of the year. Nothing is zero-filled.</li>
          <li>"thin": baseline under 1 call/day or 1,000 t/day; % of normal swings on single vessels (Iran, UAE Gulf terminals).
            Iranian loadings are largely AIS-dark.</li>
          <li>Hormuz transits are AIS-visible only. Tankers crossing with AIS off are not counted, so % of normal describes visible
            shipping activity, not physical oil flows; while the strait is disrupted the gap is suspected to be large and is flagged, not corrected.</li>
          <li>"silent": every vessel class near zero for weeks. PortWatch cannot separate a closure from an AIS gap; the Yanbu
            cross-check uses JODI and partner imports to decide.</li>
          <li>Excluded on purpose: mixed Gulf ports (Jubail, Jebel Ali, Umm Qasr, Mina Al Zour, Ras Laffan LNG, Doha, Bandar-e Pars,
            Bandar Abbas) and non-Saudi Red Sea terminals (Ras Gharib, Bashayer). Iraq's Basrah SPMs barely register in PortWatch.</li>
          <li>Raw Yanbu vs Ras Tanura daily calls: <Link
            className="text-accent-text"
            to="/physical"
          >Physical Flows</Link> · every PortWatch port and group: <Link
            className="text-accent-text"
            to="/energy/shipping"
          >Energy → Shipping</Link>.</li>
        </ul>
      </Section>
    </div>
  )
}
