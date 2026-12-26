import { Chip } from '../../components/Chip'
import { Panel } from '../../components/ResearchPanel'
import { useMemo, useState } from 'react'
import { RowsChart, parseChartDash, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { formatDate } from '../../../shared/lib/format'
import { TONE_TEXT } from '../../lib/marketPulse'
import { coverageLabel, curveBaselines, curveRows, formatSpread, formatUsd, qualityLabel, qualityTone, unitShort } from '../../lib/marketStructure'
import { NoData } from '../../components/LoadingState'
import type { CurveProduct } from '../../../shared/types/marketStructure'
import { MATURITY_NOTATION } from '../../lib/forwardCurve'

import { DASH, Fold, SERIES } from './presentation'
const POSITIVE = '#37d39a'
const NEGATIVE = '#ff6b6b'

function CurveStat({ label, value, unit, strong }: { label: string; value: string; unit?: string; strong?: boolean }) {
  return (
    <span className="whitespace-nowrap text-[11px] text-muted">
      {label} <b className={`tabular-nums ${strong ? 'text-sm text-white' : 'font-semibold text-foreground'}`}>
        {value}
      </b>{unit ? <span className="ml-0.5">
        {unit}
      </span> : null}
    </span>
  )
}

export function MarketStructureCurve({ products }: { products: CurveProduct[] }) {
  const available = products.filter(p => p.available)
  const [productId, setProductId] = useState(available[0]?.product ?? 'CL')
  const product = available.find(p => p.product === productId) ?? available[0]
  const baselines = useMemo(() => (product ? curveBaselines(product) : []), [product])
  const [compare, setCompare] = useState<string[]>([])
  if (!product) return <Panel className="scroll-mt-4"
    sources={[
      'ibkr_futures',
      'pricing'
    ]}
    title="Futures curve"
  >
    <div className="p-4">
      <NoData label="No listed curve retained." />
    </div>
  </Panel>
  const latest = product.history?.at(-1)?.date
  const chosen = (compare.length ? compare : baselines.slice(0, 2)).filter(d => baselines.includes(d)).slice(0, 2)
  const dates = latest ? [latest, ...chosen] : chosen
  const rows = curveRows(product, dates)
  const adjacent = (product.adjacent ?? []).map(a => ({ pair: `${a.near.slice(-3)}−${a.far.slice(-3)}`, value: a.value, label: `${a.near} − ${a.far}` }))
  const toggle = (d: string) => setCompare(c => (c.includes(d) ? c.filter(x => x !== d) : [...c.filter(x => baselines.includes(x)), d].slice(-2)))
  const unit = product.unit
  return (
    <Panel className="scroll-mt-4"
      sources={[
        'ibkr_futures',
        'pricing'
      ]}
      id="curve"
      title="Futures curve"
      aside={`${product.name} · ${product.price_type} ${product.trading_date} · ${product.priced}/${product.listed} priced`}
    >
      <div className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-2">
          {available.map(p => <button
            key={p.product}
            type="button"
            onClick={() => setProductId(p.product)}
            className={`rounded border px-2 py-1 text-[11px] font-semibold ${p.product === product.product ? 'border-accent/50 bg-accent/10 text-accent-text' : 'border-edge text-muted hover:text-foreground'}`}
          >
            {p.product}
          </button>)}
          {products.filter(p => !p.available).map(p => <span
            key={p.product}
            title={p.reason ?? undefined}
            className="rounded border border-dashed border-edge px-2 py-1 text-[11px] text-muted"
          >{p.product} {coverageLabel(p.coverage)}</span>)}
          <span className="ml-auto text-[11px] text-muted">Compare with:</span>
          {baselines.map(d => <button
            key={d}
            type="button"
            onClick={() => toggle(d)}
            className={`rounded border px-2 py-1 text-[11px] ${chosen.includes(d) ? 'border-amber/50 bg-amber/10 text-amber' : 'border-edge text-muted hover:text-foreground'}`}
          >
            {formatDate(d)}
          </button>)}
        </div>
        <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5 rounded-lg border border-edge/70 bg-ink/30 px-3 py-2">
          <Chip
            label={product.shape ?? 'unknown'}
            tone={product.shape === 'backwardation' ? 'positive' : product.shape === 'contango' ? 'negative' : 'warning'}
            title="Every adjacent priced pair: backwardation if all ≥ 0, contango if all ≤ 0, otherwise mixed"
          />
          {product.front_spread != null ? <CurveStat
            label="M1−M2"
            value={formatSpread(
              product.front_spread,
              unit,
              true
            )}
            unit={unitShort(unit)}
            strong
          /> : null}
          {product.slope != null ? <CurveStat label="slope" value={formatSpread(product.slope, unit, true)} unit="/month" /> : null}
          {product.butterfly != null ? <CurveStat label="M1−2·M2+M3" value={formatSpread(product.butterfly, unit, true)} /> : null}
          {product.roll_yield != null ? <CurveStat label="front roll yield" value={`${(product.roll_yield * 100).toFixed(1)}%`} unit="/yr" /> : null}
          <span className="ml-auto text-[10px] text-muted" data-testid="maturity-notation">{MATURITY_NOTATION}</span>
        </div>
        {product.contract ? <Fold label="Contract specification">
          <p>{product.contract.size.toLocaleString()} {product.contract.size_unit}/contract · tick {product.contract.tick} = {formatUsd(product.contract.tick * product.contract.size)}</p>
        </Fold> : null}
        {product.coverage && ['stale', 'closed', 'derived_settlement', 'mixed'].includes(product.coverage.state) && product.coverage.reason
          ? <p className="rounded border border-amber/30 bg-amber/5 px-2 py-1.5 text-[11px] text-amber">{product.coverage.reason}</p> : null}
        {product.expiry_note ? <p className="rounded border border-amber/30 bg-amber/5 px-2 py-1.5 text-[11px] text-amber">{product.expiry_note}</p> : null}
        <div className="grid gap-4 lg:grid-cols-[2fr_1fr]">
          <div className="h-[300px]" role="img" aria-label={`${product.name} term structure by delivery month`}>
            <RowsChart
              rows={rows}
              height={'100%'}
              x={{ kind: 'category', value: 'month' }}
              formatAxis={{ left: v => formatSpread(Number(v), unit) }}
              domain={{ left: ['auto', 'auto'] }}
              legend={true}
              series={[
                ...dates.map((d, i) => ({
                  id: d,
                  value: d,
                  label: d === latest ? `${d} (${product.price_type})` : d,
                  color: SERIES[i],
                  width: 2,
                  dash: parseChartDash(DASH[i]),
                  dots: { radius: 3 },
                })),
              ]}
              tooltip={(row, label, entries) => (
                <ChartRowTooltip
                  row={row}
                  label={label}
                  entries={entries}
                  format={(v, name) => [formatSpread(Number(v), unit), `Curve ${name}`]}
                  formatLabel={m => `Delivery ${m}`}
                />
              )}
            />
          </div>
          <div className="h-[300px]" role="img" aria-label="Adjacent month spreads: positive backwardation, negative contango">
            <RowsChart
              rows={adjacent}
              height={'100%'}
              x={{ kind: 'category', value: 'pair' }}
              formatAxis={{ left: v => formatSpread(Number(v), unit) }}
              legend={false}
              references={[{ value: 0, color: 'rgb(var(--color-muted))', label: '' }]}
              series={[
                {
                  id: 'value',
                  value: 'value',
                  label: 'value',
                  kind: 'bar',
                  barRadius: [4, 4, 0, 0],
                  bars: a => ({ fill: (a.value ?? 0) >= 0 ? POSITIVE : NEGATIVE }),
                },
              ]}
              tooltip={(row, label, entries) => (
                <ChartRowTooltip
                  row={row}
                  label={label}
                  entries={entries}
                  format={v => [`${formatSpread(Number(v), unit, true)} ${unitShort(unit)}`, 'Near − far']}
                  formatLabel={(_, p) => p?.[0]?.payload?.label ?? ''}
                />
              )}
            />
            <p className="text-center text-[10px] text-muted">Adjacent spreads · above 0 backwardation, below contango</p>
          </div>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[820px] text-left text-xs">
            <thead className="text-[10px] uppercase tracking-wider text-muted"><tr className="border-b border-edge">
              <th className="px-2 py-1.5">Rank</th>
              <th className="px-2 py-1.5">Contract</th>
              <th className="px-2 py-1.5">Delivery</th>
              <th className="px-2 py-1.5">Last trade</th>
              <th className="px-2 py-1.5 text-right">Days</th>
              <th className="px-2 py-1.5 text-right">Price</th>
              <th className="px-2 py-1.5 text-right">1D (same contract)</th>
              <th className="px-2 py-1.5 text-right">5D (same contract)</th>
              <th className="px-2 py-1.5 text-right">1D by tenor</th>
              <th className="px-2 py-1.5">Source</th>
            </tr></thead>
            <tbody>
              {(product.contracts ?? []).map((c, i) => {
                const tenor = product.tenor_changes?.[i]
                const cell = (label: string) => {
                  const ch = c.changes[label]
                  return ch?.value != null ? <span title={`vs ${ch.baseline}`}>
                    {formatSpread(
                      ch.value,
                      unit,
                      true
                    )}
                  </span> : <span
                    className="text-muted"
                    title={ch?.reason ?? undefined}
                  >—</span>
                }
                return (
                  <tr key={c.contract_id} className="border-b border-edge/50">
                    <td className="px-2 py-1">M{c.rank}</td>
                    <td className="px-2 py-1 font-semibold text-white">{c.contract_id}</td>
                    <td className="px-2 py-1">{c.delivery_month}</td>
                    <td className="px-2 py-1" title={c.expires_at ?? undefined}>{c.expiration_date}</td>
                    <td className="px-2 py-1 text-right tabular-nums">{c.days_to_expiry != null ? c.days_to_expiry.toFixed(1) : '—'}</td>
                    <td className="px-2 py-1 text-right font-semibold tabular-nums text-white">
                      {c.price != null ? formatSpread(
                        c.price,
                        unit
                      ) : <span
                        className="text-muted"
                        title={c.quote_status ?? undefined}
                      >unpriced</span>}
                    </td>
                    <td className="px-2 py-1 text-right tabular-nums">{cell('1D')}</td>
                    <td className="px-2 py-1 text-right tabular-nums">{cell('5D')}</td>
                    <td className="px-2 py-1 text-right tabular-nums">
                      {tenor?.value != null ? <span title={`M${tenor.rank} on ${tenor.baseline} was ${tenor.baseline_contract}`}>
                        {formatSpread(
                          tenor.value,
                          unit,
                          true
                        )}
                        {tenor.roll ? <sup className="text-amber"> roll</sup> : null}
                      </span> : '—'}
                    </td>
                    <td className="px-2 py-1 text-[10px]" title={[c.origin, c.quote_status].filter(Boolean).join(' · ') || undefined}>
                      <span className={TONE_TEXT[qualityTone(c.quality)]}>{qualityLabel(c.quality) ?? c.origin}</span></td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
        {product.rolls?.length ? <p className="text-[11px] text-subtle">Front rolls in retained history: {product.rolls.map(r => `${r.from_contract} → ${r.to_contract} (${formatDate(r.date)})`).join(', ')}.</p> : null}
      </div>
    </Panel>
  )
}
