import { useMemo, useState } from 'react'
import { SegmentedControl } from '../../Controls'
import { ErrorState, LoadingState } from '../../LoadingState'
import { isUnavailable, useOptions } from '../../../hooks/useOptions'
import { CALL_COLOR, fmtCount, fmtGreek, fmtIv, fmtPct, fmtPrice, fmtRatio, fmtStrike, inStrikeWindow, NEUTRAL_COLOR, PUT_COLOR, SERIES_STYLE, STRIKE_WINDOWS, utcMinute } from '../../../lib/optionsFlow'
import {
  changeRows, COMPARE_FIELD, CONVENTION_HINT, findComparison, fmtDeltaOi, fmtGammaOi, fmtGex, GAMMA_COMPARE_LABELS, mergeStrikeRows, modeFormat,
  optionExpiryLabel, STRIKE_MODES, topMovers, type ChangeField, type GammaChangeRow, type StrikeMode
} from '../../../lib/optionsGamma'
import type { GammaCompareSeries, GammaStrikesResponse } from '../../../../shared/types/optionsGamma'
import { Panel, StrikeChart, UpdatingTag, type StrikeChartRow, type StrikeSeries } from '../OptionsShared'
import { useGamma } from './GammaContext'
import { CoverageLine, NoGamma, PanelNote, QualityWarnings, SignedHint, TipRow, tooltipBox, useGammaQuery } from './GammaShared'

const NET_COLOR = '#e2e8f0'

/** Bars per mode. Calls plot up; puts are a separate colour, and mirror below zero where the API value is a positive
 * gross that the signed convention subtracts. Delta keeps the API's own sign (put delta is negative). */
function barSeries(mode: StrikeMode): StrikeSeries[] {
  const format = modeFormat(mode)
  if (mode === 'gross') return [
    { key: 'call_gross_gamma_exposure', name: 'Calls', color: CALL_COLOR, right: 'C', stack: 'g', format },
    { key: 'put_gross_gamma_exposure', name: 'Puts', color: PUT_COLOR, right: 'P', stack: 'g', format }
  ]
  if (mode === 'signed') return [
    { key: 'call_gross_gamma_exposure', name: 'Calls (+)', color: CALL_COLOR, right: 'C', stack: 's', format },
    { key: 'put_gross_gamma_exposure', name: 'Puts (−)', color: PUT_COLOR, right: 'P', stack: 's', mirror: true, format },
    { key: 'signed_gex_proxy', name: 'Net Signed GEX Proxy', color: NET_COLOR, kind: 'line', format }
  ]
  if (mode === 'gamma_oi') return [
    { key: 'call_gamma_oi', name: 'Calls', color: CALL_COLOR, right: 'C', stack: 'o', format },
    { key: 'put_gamma_oi', name: 'Puts', color: PUT_COLOR, right: 'P', stack: 'o', format }
  ]
  return [
    { key: 'call_delta_oi', name: 'Calls', color: CALL_COLOR, right: 'C', stack: 'd', format },
    { key: 'put_delta_oi', name: 'Puts', color: PUT_COLOR, right: 'P', stack: 'd', format },
    { key: 'delta_oi', name: 'Net delta', color: NET_COLOR, kind: 'line', format }
  ]
}

const CHANGE_FIELD: Record<StrikeMode, ChangeField> = { gross: 'gross_gamma_exposure', signed: 'signed_gex_proxy', gamma_oi: 'gamma_oi', delta: 'delta_oi' }
function changeSeries(mode: StrikeMode): StrikeSeries[] {
  const format = modeFormat(mode, true)
  if (mode === 'gross') return [
    { key: 'call_gross_gamma_exposure_change', name: 'Δ Calls', color: CALL_COLOR, right: 'C', stack: 'c', format },
    { key: 'put_gross_gamma_exposure_change', name: 'Δ Puts', color: PUT_COLOR, right: 'P', stack: 'c', format }
  ]
  return [{ key: `${CHANGE_FIELD[mode]}_change`, name: `Δ ${STRIKE_MODES.find(item => item.value === mode)?.label}`, color: NEUTRAL_COLOR, format }]
}

type Detail = { callVolume: number | null; putVolume: number | null; callIv: number | null; putIv: number | null }

/** Volume and IV by strike for one option expiry (aggregated per-strike endpoints, not the chain). */
function useStrikeDetail(params: Record<string, string | number | null | undefined> | null) {
  const volume = useOptions('volume', params)
  const smile = useOptions('smile', params ? { ...params, mode: 'both', compare: 'previous' } : null)
  return useMemo(() => {
    const out = new Map<number, Detail>()
    const get = (strike: number) => out.get(strike) ?? out.set(strike, { callVolume: null, putVolume: null, callIv: null, putIv: null }).get(strike)!
    const v = volume.data && !isUnavailable(volume.data) ? volume.data : null
    for (const row of v?.strikes ?? []) Object.assign(get(row.strike), { callVolume: row.call_volume, putVolume: row.put_volume })
    const s = smile.data && !isUnavailable(smile.data) ? smile.data.series.find(item => item.key === 'current') : null
    for (const point of s?.curves.calls ?? []) get(point.strike).callIv = point.iv
    for (const point of s?.curves.puts ?? []) get(point.strike).putIv = point.iv
    const snapshot = v?.snapshots.current.snapshot
    return { rows: out, capturedAt: snapshot?.captured_at ?? null, tradingDate: snapshot?.trading_date ?? null, loaded: v != null }
  }, [volume.data, smile.data])
}

function StrikeTooltip({ row, data, detail, overlays, change, changeLabel, contract }: {
  row: StrikeChartRow;
  data: GammaStrikesResponse;
  detail: Detail | undefined;
  overlays: Array<{
    key: string;
    label: string;
    format: (v: number | null) => string
  }>
  change: GammaChangeRow | undefined;
  changeLabel: string;
  contract: string
}) {
  const r = row as StrikeChartRow & Record<string, number | null | boolean | undefined>
  const n = (key: string) => (typeof r[key] === 'number' ? r[key] : null) as number | null
  const oneExpiry = data.option_expiry.selection === 'one'
  const cells = (call: string, put: string, total: string) => [call, put, total]
  const table: Array<[string, string[]]> = [
    ['OI', cells(fmtCount(n('call_open_interest')), fmtCount(n('put_open_interest')), fmtCount(n('open_interest')))],
    ['Gamma', oneExpiry ? cells(fmtGreek(n('call_gamma')), fmtGreek(n('put_gamma')), '') : ['—', '—', 'one expiry']],
    ['Gamma × OI', cells(fmtGammaOi(n('call_gamma_oi')), fmtGammaOi(n('put_gamma_oi')), fmtGammaOi(n('gamma_oi')))],
    ['Gross Gamma', cells(fmtGex(n('call_gross_gamma_exposure')), fmtGex(n('put_gross_gamma_exposure')), fmtGex(n('gross_gamma_exposure')))],
    ['Delta (Δ×OI)', cells(fmtDeltaOi(n('call_delta_oi'), true), fmtDeltaOi(n('put_delta_oi'), true), fmtDeltaOi(n('delta_oi'), true))],
    ['Volume', oneExpiry ? cells(fmtCount(detail?.callVolume), fmtCount(detail?.putVolume), '') : ['—', '—', 'one expiry']],
    ['IV', oneExpiry ? cells(fmtIv(detail?.callIv), fmtIv(detail?.putIv), '') : ['—', '—', 'one expiry']]
  ]
  return <div className={`${tooltipBox} min-w-72`}>
    <p className="font-medium text-foreground">Strike {fmtStrike(row.strike)} <span className="text-muted">· Future {contract}</span></p>
    <p className="mb-1.5 text-[11px] text-muted">{data.option_expiry.selection === 'one' && data.option_expiry.expiry
      ? `Option expiry ${optionExpiryLabel({
        option_expiry: data.option_expiry.expiry,
        trading_class: data.option_expiry.trading_class ?? '',
        expiry_kind: data.option_expiry.expiry_kind
      })}`
      : 'All option expiries of this future'}</p>
    <TipRow label="Future price" value={fmtPrice(data.future_price)} />
    <TipRow label="Moneyness" value={r.moneyness != null ? `K/F ${fmtRatio(n('moneyness'), 3)} · ${fmtPct(n('moneyness_pct'), 1)}` : '—'} />
    {!r.present ? <p className="py-1 text-amber">Strike not in the current snapshot.</p> : <>
      <div className="mt-1 grid grid-cols-[auto_1fr_1fr_1fr] gap-x-3 gap-y-0.5 border-t border-edge pt-1">
        <span />
        <span
          className="text-right"
          style={{ color: CALL_COLOR }}
        >Call</span>
        <span
          className="text-right"
          style={{ color: PUT_COLOR }}
        >Put</span>
        <span className="text-right text-muted">Total</span>
        {table.map(([label, values]) => <div key={label} className="contents">
          <span className="text-muted">{label}</span>
          {values.map((value, index) => <span key={index} className="text-right font-mono text-foreground">{value}</span>)}
        </div>)}
      </div>
      <TipRow
        label={<span className="inline-flex items-center">Signed GEX Proxy<SignedHint text={CONVENTION_HINT} /></span>}
        value={fmtGex(
          n('signed_gex_proxy'),
          true
        )}
      />
    </>}
    {overlays.length ? <div className="mt-1 border-t border-edge pt-1">{overlays.map(item =>
      <TipRow key={item.key} label={item.label} value={item.format(n(`overlay_${item.key}`))} />)}</div> : null}
    <div className="mt-1 border-t border-edge pt-1">
      <p className="text-muted">Change vs {changeLabel}</p>
      {change ? change.presence !== 'both'
        ? <p className="text-amber">{change.presence === 'current_only' ? 'New strike: not in the comparison snapshot' : 'Only in the comparison snapshot'}</p>
        : <>
          <TipRow
            label="Gross Gamma"
            value={`${fmtGex(change.gross_gamma_exposure_base as number | null)} → ${fmtGex(change.gross_gamma_exposure_now as number | null)}`}
          />
          <TipRow label="Δ Gross" value={fmtGex(change.gross_gamma_exposure_change as number | null, true)} />
          <TipRow label="Δ Signed proxy" value={fmtGex(change.signed_gex_proxy_change as number | null, true)} />
          <TipRow label="Δ OI" value={fmtCount(change.open_interest_change as number | null, true)} />
        </> : <p className="text-muted">No comparison snapshot.</p>}
    </div>
  </div>
}

function ToggleGroup({ label, options, value, onChange }: {
  label: string;
  options: Array<{
    value: string;
    label: string;
    disabled?: boolean
  }>;
  value: string[];
  onChange: (value: string[]) => void
}) {
  return <div className="flex max-w-full gap-1 overflow-x-auto rounded-lg border border-edge bg-ink/60 p-1" role="group" aria-label={label}>
    {options.map(option => {
      const on = value.includes(option.value)
      return <button
        key={option.value}
        type="button"
        aria-pressed={on}
        disabled={option.disabled}
        title={option.disabled ? 'No snapshot for this period' : undefined}
        onClick={() => onChange(on ? value.filter(item => item !== option.value) : [...value, option.value])}
        className={`whitespace-nowrap rounded-md px-3 py-1.5 text-xs font-medium transition disabled:cursor-not-allowed disabled:opacity-40 ${on ? 'bg-edge text-white shadow-sm' : 'text-muted hover:bg-hover hover:text-foreground'}`}
      >
        <span className="mr-1.5 inline-block h-0.5 w-3 align-middle" style={{ background: SERIES_STYLE[option.value]?.color ?? NEUTRAL_COLOR }} />{option.label}
      </button>
    })}
  </div>
}

function seriesNote(item: GammaCompareSeries | null) {
  if (!item) return null
  if (item.status !== 'ok') return `${item.label}: no snapshot${item.reason ? ` (${item.reason})` : ''}`
  return `${item.label}: ${item.actual_date}${item.requested_date && item.requested_date !== item.actual_date ? ` (requested ${item.requested_date}, nearest earlier snapshot)` : ''}`
}

/** 1. Gamma by strike and 2. Change in gamma by strike, for the focus contract (one expiry or all summed). */
export function GammaStrikes() {
  const g = useGamma()
  const [mode, setMode] = useState<StrikeMode>('gross')
  const [overlays, setOverlays] = useState<string[]>(['previous'])
  const strikes = useGammaQuery('gamma-strikes', g.focusParams)
  const compare = useGammaQuery('gamma-compare', g.focusParams ? { ...g.focusParams, compare: g.compareList } : null)
  const detailParams = g.expiry && g.focus ? { future: g.focus, expiry: g.expiry.expiry, class: g.expiry.tradingClass, as_of: g.asOf } : null
  const detail = useStrikeDetail(detailParams)

  const data = strikes.data
  const series = useMemo(() => compare.data?.series ?? [], [compare.data])
  const F = data?.future_price ?? null
  const visibleOverlays = overlays.filter(key => series.some(item => item.key === key && item.status === 'ok'))
  const rows = inStrikeWindow(mergeStrikeRows(data?.strikes ?? [], series, mode, visibleOverlays), F, g.window)
  const current = findComparison(series, 'current')
  const comparison = findComparison(series, g.compareKey)
  const changes = useMemo(() => inStrikeWindow(changeRows(current, comparison), F, g.window), [current, comparison, F, g.window])
  const changeByStrike = useMemo(() => new Map(changes.map(row => [row.strike, row])), [changes])
  const compareName = g.compareKey ? (GAMMA_COMPARE_LABELS[g.compareKey] ?? g.compareKey) : 'comparison'
  const changeLabel = comparison?.status === 'ok' ? `${compareName} (${comparison.actual_date})` : compareName
  const contract = g.code(g.focus)
  const format = modeFormat(mode)

  const overlayOptions = ['current', 'previous', '1w', '1m', ...(series.some(item => item.key === 'custom') ? ['custom'] : [])].map(key => {
    const item = series.find(s => s.key === key)
    return {
      value: key,
      label: key === 'custom' ? `Custom ${item?.requested_date ?? ''}` : GAMMA_COMPARE_LABELS[key],
      disabled: !!item && item.status !== 'ok'
    }
  })
  const chartSeries: StrikeSeries[] = [
    ...barSeries(mode),
    ...visibleOverlays.map(key => ({
      key: `overlay_${key}`, name: `${GAMMA_COMPARE_LABELS[key] ?? 'Custom'} · ${STRIKE_MODES.find(item => item.value === mode)?.label}`,
      color: SERIES_STYLE[key]?.color ?? NEUTRAL_COLOR, kind: 'line' as const, dashed: key !== 'current', format
    }))
  ]
  const overlayTips = visibleOverlays.map(key => ({
    key,
    label: `${GAMMA_COMPARE_LABELS[key] ?? 'Custom'} (${COMPARE_FIELD[mode].replaceAll(
      '_',
      ' '
    )})`,
    format
  }))
  const movers = topMovers(changes, CHANGE_FIELD[mode])
  const tooltip = (row: StrikeChartRow) => data ? <StrikeTooltip row={row} data={data} detail={detail.rows.get(row.strike)} overlays={overlayTips}
    change={changeByStrike.get(row.strike)} changeLabel={changeLabel} contract={contract} /> : null

  const windowControl = <SegmentedControl
    label="Strike range"
    value={g.window}
    onChange={value => g.set(
      'window',
      value
    )}
    options={STRIKE_WINDOWS.map(item => ({ ...item }))}
  />
  const subtitleScope = `${g.label(
    data?.future?.contract_rank,
    data?.future?.contract ?? g.focus
  )} · ${g.expiry ? optionExpiryLabel({
    option_expiry: g.expiry.expiry,
    trading_class: g.expiry.tradingClass
  }) : 'all option expiries summed'}`

  let body: React.ReactNode
  if (strikes.error) body = <ErrorState message={strikes.error} />
  else if (!g.focusParams) body = g.contractsQuery.loading ? <LoadingState label="Loading contracts…" /> : <NoGamma reason={g.view.kind === 'rank' ? `No futures contract at rank ${g.view.rank} in this snapshot.` : 'No contract with options data in this snapshot.'} />
  else if (!data) body = <LoadingState label="Loading gamma by strike…" />
  else if (data.status !== 'ok') body = <NoGamma reason={data.reason} />
  else body = <>
    <StrikeChart
      rows={rows}
      series={chartSeries}
      futurePrice={F}
      yFormat={value => modeFormat(mode)(value).replace(
        / .*/,
        ''
      )}
      zeroLine
      tooltip={tooltip}
      height={360}
    />
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
      <CoverageLine coverage={data.quality.coverage} label={`${contract}:`} />
      {mode === 'signed' ? <PanelNote>
        <span className="inline-flex items-center">Signed GEX Proxy = calls + / puts −<SignedHint text={CONVENTION_HINT} /></span>
      </PanelNote> : null}
      {g.expiry && detail.loaded && detail.tradingDate && data.quality.snapshot && detail.tradingDate !== data.quality.snapshot.trading_date
        ? <PanelNote>Volume / IV in tooltips come from a different trading date ({utcMinute(detail.capturedAt)}) than the gamma snapshot.</PanelNote> : null}
      {series.filter(item => item.key !== 'current' && overlays.includes(item.key)).map(item => <PanelNote key={item.key}>{seriesNote(item)}</PanelNote>)}
    </div>
    <QualityWarnings quality={data.quality} />
  </>

  return <div className="space-y-4">
    <Panel title="1 · Gamma by Strike" subtitle={`${subtitleScope}. ${data?.units?.gross_gamma_exposure ?? 'USD of delta notional per 1% move'}.`}
      actions={<><UpdatingTag loading={strikes.loading && data != null} />
        <SegmentedControl label="Gamma by strike mode" value={mode} onChange={setMode} options={STRIKE_MODES} />
        <ToggleGroup label="Overlay snapshots" options={overlayOptions} value={overlays} onChange={setOverlays} />
        {windowControl}</>}>
      {body}
    </Panel>
    <Panel
      title="2 · Change in Gamma by Strike"
      subtitle={comparison?.status === 'ok' ? `Current vs ${changeLabel} on the same contract (${contract}). Strikes present on one side only have no change.` : `Current vs ${compareName}`}
      actions={<UpdatingTag loading={compare.loading && compare.data != null} />}
    >
      {compare.error ? <ErrorState message={compare.error} />
        : !g.compareKey ? <NoGamma label="Pick a custom comparison date." />
        : !compare.data ? (g.focusParams ? <LoadingState label="Loading comparison…" /> : null)
        : compare.data.status !== 'ok' ? <NoGamma reason={compare.data.reason} />
        : !comparison || comparison.status !== 'ok' ? <NoGamma
                label={`${compareName}: no snapshot available.`}
                reason={comparison?.reason ?? 'History exists only from the day the options collector started.'}
              />
        : <>
          <StrikeChart
                    rows={changes}
                    series={changeSeries(mode)}
                    futurePrice={F}
                    yFormat={value => modeFormat(
                      mode,
                      true
                    )(value).replace(
                      / .*/,
                      ''
                    )}
                    zeroLine
                    height={280}
            tooltip={row => data && <StrikeTooltip
                      row={{
                        ...(data.strikes.find(s => s.strike === row.strike) ?? { strike: row.strike }),
                        present: data.strikes.some(s => s.strike === row.strike)
                      }}
              data={data}
                      detail={detail.rows.get(row.strike)}
                      overlays={[]}
                      change={changeByStrike.get(row.strike)}
                      changeLabel={changeLabel}
                      contract={contract}
                    />}
            emptyLabel="No strike-level change in this range."
                  />
          {movers.length ? <div className="overflow-x-auto">
            <table className="w-full min-w-[420px] text-xs">
              <caption className="pb-1 text-left text-[11px] text-muted">Largest moves ({STRIKE_MODES.find(item => item.value === mode)?.label})</caption>
              <thead>
                        <tr className="text-left text-muted">
                          <th className="py-1 font-medium">Strike</th>
                          <th className="font-medium text-right">
                            {compareName}
                          </th>
                          <th className="font-medium text-right">Current</th>
                          <th className="font-medium text-right">Change</th>
                        </tr>
                      </thead>
              <tbody>{movers.map(row => {
                const f = CHANGE_FIELD[mode], fmt = modeFormat(mode), chg = row[`${f}_change`] as number
                return <tr key={row.strike} className="border-t border-edge">
                  <td className="py-1 font-mono">{fmtStrike(row.strike)}</td>
                  <td className="text-right font-mono text-muted">{fmt(row[`${f}_base`] as number | null)}</td>
                  <td className="text-right font-mono">{fmt(row[`${f}_now`] as number | null)}</td>
                  <td className={`text-right font-mono ${chg > 0 ? 'text-positive' : chg < 0 ? 'text-negative' : ''}`}>{modeFormat(mode, true)(chg)}</td>
                </tr>
              })}</tbody>
            </table>
          </div> : null}
          <CoverageLine coverage={comparison.coverage} label={`${compareName} snapshot:`} />
        </>}
      {compare.data?.status === 'ok' ? <QualityWarnings quality={compare.data.quality} /> : null}
    </Panel>
  </div>
}
