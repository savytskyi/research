import { useState, type FormEvent } from 'react'
import { SegmentedControl } from '../../Controls'
import { ErrorState, LoadingState } from '../../LoadingState'
import { CALL_COLOR, fmtPrice, fmtShare, inStrikeWindow, PUT_COLOR } from '../../../lib/optionsFlow'
import {
  DEALER_REGIME_TEXT, DEALER_SCENARIO_CHOICES, dealerStrikeRows, fmtFutures, fmtGex, fmtMove, hedgeText, optionExpiryLabel
} from '../../../lib/optionsGamma'
import type { DealerHedge, DealerScenarioId } from '../../../../shared/types/optionsGamma'
import { Panel, StrikeChart, UpdatingTag, type StrikeSeries } from '../OptionsShared'
import { DeltaSensitivity, ScenarioStat as Stat } from '../DeltaSensitivity'
import { useGamma } from './GammaContext'
import { CoverageLine, NoGamma, PanelNote, QualityWarnings, SignedHint, useGammaQuery } from './GammaShared'

const NET_COLOR = '#e2e8f0'
const TONE = { positive: 'text-positive', negative: 'text-negative', neutral: 'text-foreground' } as const
const EXCLUDES = 'Excludes changes in implied volatility, time, inventory, existing hedges and other options or positions.'

function HedgeStat({ local, check, choice }: { local: DealerHedge | null; check: DealerHedge | null; choice: DealerScenarioId }) {
  if (!local) return <Stat label="Hedge" value="—" />
  const tone = local.action === 'none' ? undefined : local.with_move ? TONE.negative : TONE.positive
  return <Stat
    label={<>Scenario {choice} hedge, CL {fmtMove(local.move)}<SignedHint text={`Local gamma: hedge ≈ −(net dealer gamma) × move. ${EXCLUDES}`} /></>}
    value={hedgeText(local)}
    tone={tone}
    detail={<>{fmtFutures(local.hedge_futures)}{local.with_move != null ? (local.with_move ? ' · with the move' : ' · against the move') : ''}
      {check ? <> · Black-76 static IV: {fmtFutures(check.hedge_futures)}</> : null}</>}
  />
}

/** Options Flow -> Gamma: two hypothetical dealer positionings of the focus contract's open interest, the net gamma they
 * imply, and the futures a delta-neutral dealer would trade for a ±$1 move. Every figure comes from gamma-dealer-scenarios. */
export function GammaDealerScenarios() {
  const g = useGamma()
  const [choice, setChoice] = useState<DealerScenarioId>('A')
  const [shock, setShock] = useState<{ iv_shift: number; elapsed_days: number }>()
  const query = useGammaQuery('gamma-dealer-scenarios', g.focusParams ? { ...g.focusParams, ...shock } : null)
  function applyShock(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setShock({ iv_shift: Number(form.get('iv_shift')), elapsed_days: Number(form.get('elapsed_days')) })
  }
  const data = query.data
  const scenario = data?.scenarios.find(item => item.id === choice) ?? null
  const F = data?.future_price ?? null
  const rows = inStrikeWindow(dealerStrikeRows(scenario), F, g.window)
  const regime = scenario?.regime ? DEALER_REGIME_TEXT[scenario.regime] : null
  const scope = `${g.label(
    data?.future?.contract_rank,
    data?.future?.contract ?? g.focus
  )} · ${g.expiry ? optionExpiryLabel({
    option_expiry: g.expiry.expiry,
    trading_class: g.expiry.tradingClass
  }) : 'all option expiries'}`
  const fmt = (value: number | null) => fmtGex(value, true)
  const series: StrikeSeries[] = [
    { key: 'call_dealer_gex', name: `Calls (${choice === 'A' ? 'dealers long' : 'dealers short'})`, color: CALL_COLOR, right: 'C', stack: 'd', format: fmt },
    { key: 'put_dealer_gex', name: `Puts (${choice === 'A' ? 'dealers short' : 'dealers long'})`, color: PUT_COLOR, right: 'P', stack: 'd', format: fmt },
    { key: 'dealer_gex', name: 'Net modeled dealer gamma', color: NET_COLOR, kind: 'line', format: fmt }
  ]
  const proxy = data?.reference.signed_gex_proxy ?? null

  let body: React.ReactNode
  if (query.error) body = <ErrorState message={query.error} />
  else if (!g.focusParams) body = <NoGamma label="No contract with options data in this snapshot." />
  else if (!data) body = <LoadingState label="Loading dealer scenarios…" />
  else if (data.status !== 'ok' || !scenario) body = <NoGamma reason={data.reason} />
  else body = <>
    <p className="text-xs text-subtle"><span className="font-semibold text-white">{scenario.label}</span>
      <span className="text-muted"> — hypothetical. {choice === 'A' ? 'Customers sell calls and buy puts.' : 'Customers buy calls and sell puts.'}</span></p>
    <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
      <Stat label={<>Net modeled dealer gamma<SignedHint text={scenario.description} /></>}
        value={`${fmtFutures(scenario.net_gamma_futures)} /$1`} tone={regime ? TONE[regime.tone] : undefined}
        detail={<>{fmtGex(scenario.net_dealer_gex, true)} · {fmtShare(scenario.net_to_gross)} of gross</>} />
      <Stat
        label={`Hedging under scenario ${choice}`}
        value={regime ? `${regime.label} (if ${choice})` : '—'}
        tone={regime ? TONE[regime.tone] : undefined}
        detail={regime?.detail}
      />
      {scenario.hedges.map(hedge => <HedgeStat key={hedge.local?.move ?? 0} local={hedge.local} check={hedge.static_iv} choice={choice} />)}
    </dl>
    <StrikeChart rows={rows} series={series} futurePrice={F} yFormat={value => fmtGex(value, true).replace(/ .*/, '')} zeroLine height={240} />
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
      <PanelNote>
        Reference · Signed GEX Proxy (calls +, puts −): <span className="font-mono text-foreground">{fmtGex(proxy, true)}</span>
        {' '}— the same signs as scenario A, so A equals it by construction; B is its mirror image.
      </PanelNote>
      <CoverageLine coverage={data.quality.coverage} label={`${g.code(data.future?.contract ?? g.focus)}:`} />
    </div>
    <details className="text-[11px] text-muted">
      <summary className="cursor-pointer">Method and limits</summary>
      <ul className="mt-1 list-disc space-y-0.5 pl-5">
        <li>Dealer gamma = scenario sign × IBKR gamma × OI × option multiplier ÷ futures multiplier ({fmtPrice(data.futures_multiplier ?? null).replace(
          /\.00$/,
          ''
        )} bbl), in futures contracts of delta per $1/bbl. Each option is measured against its own underlying future ({g.code(data.future?.contract)} at {fmtPrice(F)}).</li>
        <li>Hedge (local gamma) ≈ −net dealer gamma × move: the futures a delta-neutral dealer would trade back. The Black-76
          figure reprices every option's delta at F ± $1 with its observed IV, strike and expiry held fixed{data.short_dated_gamma_share != null ? ` (${fmtShare(data.short_dated_gamma_share)} of gamma expires within 2 days)` : ''}.</li>
        <li>{EXCLUDES} Open interest does not show who is long or short: these are hypothetical scenarios, not actual dealer gamma or real futures orders.</li>
      </ul>
    </details>
    <QualityWarnings quality={data.quality} />
    {data.symbol === 'CL' ? <section className="space-y-3 border-t border-edge pt-4" aria-label="Vanna and charm">
      <h3 className="text-sm font-semibold text-foreground">Vanna and charm</h3>
      <form className="flex flex-wrap items-end gap-3" onSubmit={applyShock}>
        <label className="flex flex-col gap-1 text-xs text-muted">IV shift (vol points)
          <input className="w-28 rounded-md border border-edge bg-ink px-2 py-1 text-foreground"
            name="iv_shift" type="number" min={-20} max={20} step="any" defaultValue={shock?.iv_shift ?? 1} required />
        </label>
        <label className="flex flex-col gap-1 text-xs text-muted">Elapsed days
          <input className="w-28 rounded-md border border-edge bg-ink px-2 py-1 text-foreground"
            name="elapsed_days" type="number" min={0} max={30} step="any" defaultValue={shock?.elapsed_days ?? 1} required />
        </label>
        <button type="submit" className="rounded-md border border-edge bg-panel px-3 py-1 text-xs text-foreground hover:bg-ink">
          Apply scenario
        </button>
      </form>
      {data.delta_sensitivity && scenario.delta_sensitivity
        ? <DeltaSensitivity coverage={data.delta_sensitivity} sensitivity={scenario.delta_sensitivity}
          choice={choice} price={F} window={g.window} unit="futures contracts" rate={data.rate}
          model="European Black-76 approximation for American-style WTI options" />
        : <PanelNote>No option rows with usable IV, price, time and open interest.</PanelNote>}
    </section> : null}

  </>

  return <Panel title="Dealer Gamma Scenarios · hypothetical"
    subtitle={`${scope}. What-if dealer positioning; not actual dealer gamma or real futures orders.`}
    actions={<><UpdatingTag loading={query.loading && data != null} />
      <SegmentedControl label="Dealer scenario" value={choice} onChange={setChoice} options={DEALER_SCENARIO_CHOICES.map(item => ({ ...item }))} /></>}>
    {body}
  </Panel>
}
