import { useState } from 'react'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { SegmentedControl } from '../../Controls'
import { ErrorState, LoadingState } from '../../LoadingState'
import { fmtPct, fmtPrice, fmtShare, fmtUsd, SERIES_STYLE } from '../../../lib/optionsFlow'
import { findComparison, fmtGex, GAMMA_COMPARE_LABELS, mergeProfiles, optionExpiryLabel, scenarioLabel, type ProfileMetric } from '../../../lib/optionsGamma'
import type { GammaCrossing, GammaProfileResponse } from '../../../../shared/types/optionsGamma'
import { Panel, UpdatingTag } from '../OptionsShared'
import { useGamma } from './GammaContext'
import { CoverageLine, NoGamma, PanelNote, QualityWarnings, SignedHint, TipRow, tooltipBox, useGammaQuery } from './GammaShared'

const KEYS = ['current', 'previous', '1w'] as const
type Key = typeof KEYS[number]
const FLIP_COLOR = '#f5b942'

function crossingText(crossing: GammaCrossing) {
  return `${fmtPrice(crossing.price)} (${crossing.distance > 0 ? '+' : ''}${fmtPrice(crossing.distance)}, ${fmtPct(
    crossing.distance_pct,
    1
  )}) · ${crossing.direction === 'negative_to_positive' ? '− → + as price rises' : '+ → − as price rises'}`
}

function ProfileTooltip({ active, payload, metric, labels }: {
  active?: boolean;
  payload?: Array<{ payload: Record<string, number | null> }>;
  metric: ProfileMetric;
  labels: Record<string, string>
}) {
  const row = active && payload?.[0]?.payload
  if (!row) return null
  return <div className={tooltipBox}>
    <p className="mb-1 font-medium text-foreground">Futures price {fmtPrice(row.price)}</p>
    {KEYS.filter(key => row[key] != null).map(key => <TipRow
      key={key}
      label={<span className="flex items-center gap-1.5">
        <span
          className="h-0.5 w-3"
          style={{ background: SERIES_STYLE[key].color }}
        />
        {labels[key]}
      </span>}
      value={fmtGex(row[key], metric === 'signed_gex')}
    />)}
  </div>
}

/** 3. Static-IV gamma price profile of the focus contract, signed by the selected scenario. */
export function GammaProfile() {
  const g = useGamma()
  const [metric, setMetric] = useState<ProfileMetric>('signed_gex')
  const [shown, setShown] = useState<Key[]>(['current', 'previous', '1w'])
  const base = g.focusParams ? { ...g.focusParams, scenario: g.scenario } : null
  const current = useGammaQuery('gamma-profile', base)
  // Earlier profiles: the same actual contract at the snapshot each comparison resolved to.
  const compare = useGammaQuery('gamma-compare', g.focusParams ? { ...g.focusParams, compare: g.compareList } : null)
  const at = (key: Key) => {
    const snapshot = findComparison(compare.data?.series, key)?.snapshot
    return base && snapshot ? { ...base, as_of: snapshot.captured_at } : null
  }
  const previous = useGammaQuery('gamma-profile', at('previous'))
  const week = useGammaQuery('gamma-profile', at('1w'))
  const profiles: Record<Key, GammaProfileResponse | null> = {
    current: current.data?.status === 'ok' ? current.data : null,
    previous: previous.data?.status === 'ok' ? previous.data : null,
    '1w': week.data?.status === 'ok' ? week.data : null
  }
  const labels: Record<string, string> = {
    current: 'Current',
    previous: `Previous${profiles.previous?.quality.snapshot ? ` · ${profiles.previous.quality.snapshot.trading_date}` : ''}`,
    '1w': `1W${profiles['1w']?.quality.snapshot ? ` · ${profiles['1w'].quality.snapshot.trading_date}` : ''}`
  }
  const visible = KEYS.filter(key => profiles[key] && (key === 'current' || shown.includes(key)))
  const rows = mergeProfiles(visible.map(key => ({ key, points: profiles[key]!.points })), metric)
  const p = profiles.current
  const signed = metric === 'signed_gex'
  const peak = p?.gross_gamma_max
  // Crossings arrive as separate JSON objects: the nearest one is matched by price, not identity.
  const isPrimary = (crossing: GammaCrossing) => crossing.price === p?.nearest_zero_crossing?.price

  let body: React.ReactNode
  if (current.error) body = <ErrorState message={current.error} />
  else if (!base) body = g.contractsQuery.loading ? <LoadingState label="Loading contracts…" /> : <NoGamma />
  else if (!current.data) body = <LoadingState label="Loading price profile…" />
  else if (!p) body = <NoGamma reason={current.data.reason} />
  else body = <>
    <div style={{ height: 340 }} className="w-full" role="img" aria-label={`${signed ? 'Signed GEX' : 'Gross gamma'} profile over hypothetical futures prices`}>
      <RowsChart
        rows={rows}
        height={'100%'}
        x={{ kind: 'numeric', value: 'price', tick: value => fmtPrice(value) }}
        formatAxis={{ left: value => fmtUsd(value) }}
        legend={true}
        references={[{ value: 0, color: '#64748b', label: '' }]}
        vertical={[
          {
            at: p.future_price ?? undefined,
            color: 'rgb(var(--color-foreground))',
            opacity: 0.55,
            dash: parseChartDash('3 3'),
            label: `F ${fmtPrice(p.future_price)}`,
          },
          ...visible
            .filter(key => key !== 'current')
            .flatMap(key =>
              profiles[key]?.future_price != null
                ? [
                    {
                      at: profiles[key]!.future_price!,
                      color: SERIES_STYLE[key].color,
                      opacity: 0.4,
                      dash: parseChartDash('2 4'),
                      label: '',
                    },
                  ]
                : []
            ),
          ...(signed
            ? p.zero_crossings.map(crossing => ({
                at: crossing.price,
                color: FLIP_COLOR,
                width: isPrimary(crossing) ? 1.6 : 1,
                dash: parseChartDash(isPrimary(crossing) ? undefined : '4 3'),
                label: `Flip proxy ${fmtPrice(crossing.price)}`,
              }))
            : []),
        ]}
        points={[
          ...(signed
            ? p.zero_crossings.map(crossing => ({
                at: crossing.price,
                value: 0,
                radius: 4,
                fill: FLIP_COLOR,
                stroke: 'rgb(var(--color-ink))',
                label: '',
              }))
            : []),
          ...(signed
            ? visible
                .filter(key => key !== 'current' && profiles[key]?.nearest_zero_crossing)
                .map(key => ({
                  at: profiles[key]!.nearest_zero_crossing!.price,
                  value: 0,
                  radius: 3.5,
                  fill: SERIES_STYLE[key].color,
                  stroke: 'rgb(var(--color-ink))',
                  label: '',
                }))
            : []),
          ...(!signed && peak
            ? [
                {
                  at: peak.price,
                  value: peak.value,
                  radius: 4,
                  fill: '#4cc9f0',
                  stroke: 'rgb(var(--color-ink))',
                  label: `Peak ${fmtPrice(peak.price)}`,
                },
              ]
            : []),
        ]}
        shading={[
          ...(!signed
            ? (p.gross_gamma_zones ?? []).map(zone => ({ from: zone.low, to: zone.high, fill: '#4cc9f0', opacity: 0.06 }))
            : []),
        ]}
        series={[
          ...visible.map(key => ({
            id: key,
            value: key,
            label: labels[key],
            color: SERIES_STYLE[key].color,
            width: SERIES_STYLE[key].width,
            dash: parseChartDash(SERIES_STYLE[key].dash),
            splitMissing: false,
            interpolation: 'monotone' as const,
          })),
        ]}
        tooltip={(row, _label, entries) => (
          <ProfileTooltip metric={metric} labels={labels} active payload={rowTooltipEntries(row, entries)} />
        )}
      />
    </div>
    {signed ? <div className="space-y-0.5 text-[11px]">
      {p.zero_crossings.length
        ? p.zero_crossings.map(crossing => <p key={crossing.price} className={isPrimary(crossing) ? 'text-amber' : 'text-muted'}>
          {isPrimary(crossing) ? 'Gamma flip proxy (nearest)' : 'Zero crossing'}: <span className="font-mono">{crossingText(crossing)}</span></p>)
        : <p className="text-muted">No zero crossing within the price grid{g.scenario !== 'calls_positive_puts_negative' ? `: under “${scenarioLabel(g.scenario)}” every option has the same sign` : ''}.</p>}
      {KEYS.filter(key => key !== 'current' && visible.includes(key) && profiles[key]?.nearest_zero_crossing).map(key =>
        <p
          key={key}
          className="text-muted"
        >{labels[key]} flip proxy: <span className="font-mono">
            {fmtPrice(profiles[key]!.nearest_zero_crossing!.price)}
          </span></p>)}
    </div> : peak ? <PanelNote>Gross gamma peaks at {fmtPrice(peak.price)} ({fmtGex(peak.value)}){peak.at_grid_edge ? ' at the grid edge: the maximum may lie beyond it' : ''}. Shaded: prices where gross ≥ 80% of the peak.</PanelNote> : null}
    <PanelNote>{p.definitions?.gamma_profile ?? p.label} Rate {p.rate ? `${(p.rate.rate * 100).toFixed(2)}% (${p.rate.source}${p.rate.fallback ? ', fallback' : ''})` : '—'}.
      {p.model_check?.model_to_observed_gross != null ? ` Model gross at F is ${fmtShare(p.model_check.model_to_observed_gross)} of the observed.` : ''}
      {p.profile_coverage?.excluded_rows ? ` ${p.profile_coverage.excluded_rows} option rows excluded (${fmtShare(p.profile_coverage.used_share_of_observed_gross)} of observed gross used).` : ''}</PanelNote>
    <CoverageLine coverage={p.quality.coverage} label={`${g.code(g.focus)}:`} />
    <QualityWarnings quality={p.quality} />
  </>

  const scope = `${g.label(
    p?.future?.contract_rank,
    p?.future?.contract ?? g.focus
  )} · ${g.expiry ? optionExpiryLabel({
    option_expiry: g.expiry.expiry,
    trading_class: g.expiry.tradingClass
  }) : 'all expiries'}`
  return <Panel
    title={<span className="inline-flex items-center">3 · Gamma Price Profile{signed ? <SignedHint /> : null}</span>}
    subtitle={`${scope} · ${signed ? `Signed GEX under scenario “${scenarioLabel(g.scenario)}” (proxy)` : 'Gross gamma'}, USD per 1% move, recomputed at each hypothetical CL price with IV held (static-IV).`}
    actions={<>
      <UpdatingTag loading={current.loading && current.data != null} />
      <SegmentedControl
        label="Profile metric"
        value={metric}
        onChange={setMetric}
        options={[
          {
            value: 'signed_gex',
            label: 'Signed GEX Profile'
          },
          {
            value: 'gross_gamma_exposure',
            label: 'Gross Gamma Profile'
          }
        ]}
      />
      <div className="flex gap-1" role="group" aria-label="Earlier profiles">
        {(['previous', '1w'] as const).map(key => {
          const missing = !profiles[key]
          const resolution = findComparison(compare.data?.series, key)
          return <button
            key={key}
            type="button"
            aria-pressed={shown.includes(key)}
            disabled={missing}
            title={missing ? (resolution?.reason ?? 'No snapshot for this period') : undefined}
            onClick={() => setShown(value => value.includes(key) ? value.filter(item => item !== key) : [...value, key])}
            className={`rounded-md border border-edge px-2.5 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-40 ${shown.includes(key) && !missing ? 'bg-edge text-white' : 'text-muted'}`}
          >
            <span className="mr-1.5 inline-block h-0.5 w-3 align-middle" style={{ background: SERIES_STYLE[key].color }} />{GAMMA_COMPARE_LABELS[key]}
          </button>
        })}
      </div>
    </>}
  >
    {body}
  </Panel>
}
