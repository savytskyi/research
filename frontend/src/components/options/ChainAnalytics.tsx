import { useState } from 'react'
import { SegmentedControl } from '../Controls'
import { DEALER_SCENARIO_CHOICES } from '../../lib/optionsGamma'
import type { ChainAnalyticsResult, DealerScenarioId } from '../../../shared/types/optionsGamma'
import { DeltaSensitivity, ScenarioStat } from './DeltaSensitivity'
import { moveLabel } from './ExpectedMove'
import { Panel } from './OptionsShared'

export function ChainAnalytics({ analytics }: { analytics: ChainAnalyticsResult }) {
  const [choice, setChoice] = useState<DealerScenarioId>('A')
  const sensitivity = analytics.scenarios?.[choice]
  const straddle = analytics.straddle_move
  const unit = analytics.price_unit
  return <Panel title="Expected Move, Vanna and Charm"
    subtitle="Analytics for the selected expiry, underlying and captured strikes."
    actions={sensitivity ? <SegmentedControl label="Dealer scenario" value={choice} onChange={setChoice}
      options={DEALER_SCENARIO_CHOICES.map(item => ({ ...item }))} /> : null}>
    {analytics.reason ? <>
      <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
        {['±1σ implied move', 'Quoted straddle', 'Vanna', 'Charm'].map(label =>
          <ScenarioStat key={label} label={label} value="Unavailable" />)}
      </dl>
      <p className="text-sm text-muted">{analytics.reason}</p>
    </> : <>
      <dl className="grid gap-2 sm:grid-cols-2">
        <ScenarioStat label="±1σ implied move" value={moveLabel(analytics.implied_move, unit)}
          detail={analytics.implied_move == null ? 'No qualified near-ATM IV.' : analytics.iv_source} />
        <ScenarioStat label="Quoted straddle" value={moveLabel(straddle?.move, unit, false)}
          detail={straddle ? `Strike ${straddle.strike} · call plus put midpoints` : 'No qualified near-ATM call and put at the same strike.'} />
      </dl>
      <p className="text-xs text-muted">
        {analytics.exercise_style === 'american' ? 'American' : 'European'} exercise · Multiplier {analytics.multiplier?.toLocaleString()}
        {analytics.feed ? ` · ${analytics.feed} feed` : ''}
        {analytics.expiry_at && ` · Move horizon ${analytics.expiry_at.slice(0, 10)} ${analytics.expiry_at.slice(11, 16)} ET`}
        {analytics.last_trade_at && analytics.last_trade_at !== analytics.expiry_at
          && ` · Last trade ${analytics.last_trade_at.slice(0, 10)} ${analytics.last_trade_at.slice(11, 16)} ET`}
      </p>
      {sensitivity && analytics.delta_sensitivity ? <DeltaSensitivity coverage={analytics.delta_sensitivity}
        sensitivity={sensitivity} choice={choice} price={analytics.reference_price ?? null} unit={analytics.hedge_unit ?? ''}
        model={analytics.model ?? ''} rate={analytics.rate} /> : <>
        <p className="text-sm text-muted">Vanna and charm are unavailable without qualified IV, pricing inputs and reported open interest.</p>
        {!!Object.keys(analytics.excluded ?? {}).length && <ul className="text-xs text-muted">
          {Object.entries(analytics.excluded ?? {}).map(([reason, item]) =>
            <li key={reason}>{item.rows} excluded · {reason.replaceAll('_', ' ')}</li>)}
        </ul>}
      </>}
      {analytics.listed != null && <p className="text-xs text-muted">{analytics.listed.toLocaleString()} contracts in the chain selection.</p>}
    </>}
  </Panel>
}
