import { Link } from 'react-router-dom'
import { ErrorState, LoadingState } from '../LoadingState'
import { GammaProvider, useGamma } from './gamma/GammaContext'
import { GammaCalendar } from './gamma/GammaCalendar'
import { GammaCurve } from './gamma/GammaCurve'
import { GammaDealerScenarios } from './gamma/GammaDealerScenarios'
import { GammaFilters } from './gamma/GammaFilters'
import { GammaHeatmap } from './gamma/GammaHeatmap'
import { GammaHistory } from './gamma/GammaHistory'
import { GammaOiChanges } from './gamma/GammaOiChanges'
import { GammaProfile } from './gamma/GammaProfile'
import { NoGamma } from './gamma/GammaShared'
import { GammaStrikes } from './gamma/GammaStrikes'
import { GammaSummary } from './gamma/GammaSummary'

function GammaBody() {
  const g = useGamma()
  if (g.contractsQuery.error) return <ErrorState message={g.contractsQuery.error} />
  if (!g.contracts) return <LoadingState label="Loading gamma snapshot…" />
  if (g.contracts.status !== 'ok') return <NoGamma reason={g.contracts.reason} label="No full-chain gamma snapshot yet." />
  return <div className="space-y-4">
    <GammaSummary />
    <GammaStrikes />
    <GammaOiChanges />
    <GammaDealerScenarios />
    <GammaProfile />
    <GammaCurve />
    <GammaHistory />
    <GammaHeatmap />
    <GammaCalendar />
  </div>
}

/** Options Flow -> Gamma: CL options gamma / signed GEX proxy across the futures curve, strikes and time.
 * Every figure comes from /api/options/gamma-*; signed figures are scenario proxies, never observed dealer positioning. */
export function OptionsGamma() {
  return <GammaProvider>
    <div className="space-y-4">
      <Link className="text-sm text-accent-text hover:underline" to="/quantlab?study=cl_options">CL gamma and expected-move studies</Link>
      <GammaFilters />
      <GammaBody />
    </div>
  </GammaProvider>
}
