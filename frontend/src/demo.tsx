import { createRoot } from 'react-dom/client'
import { ChartFrame } from '@savytskyi/charts/components/ChartFrame'
import { fanSeries, largeOhlcv, strikeMatrix } from '@savytskyi/charts/examples'
import { ComparisonChart } from '@savytskyi/charts/views/ComparisonChart'
import { MatrixChart } from '@savytskyi/charts/views/MatrixChart'
import { OhlcvChart } from '@savytskyi/charts/views/OhlcvChart'
import { ResearchLogo } from './components/ResearchLogo'
import './index.css'

// Keep this entry independent of the dashboard, user preferences and data clients.
const source = import.meta.env.VITE_SOURCE_URL
const bars = largeOhlcv(1500)
const forecast = fanSeries()
const matrix = strikeMatrix()

createRoot(document.getElementById('root')!).render(
  <main className="mx-auto max-w-screen-xl space-y-5 px-4 py-8 text-foreground sm:px-8">
    <header className="space-y-2">
      <ResearchLogo />
      <h1 className="text-2xl font-semibold text-white">Interactive chart demo</h1>
      <p className="text-sm text-muted">All prices, volumes and scenarios are synthetic and generated in your browser.</p>
    </header>
    <ChartFrame status="ready" title="Simulated market · Price and volume" subtitle="Drag to pan, scroll to zoom and double-click to reset.">
      <OhlcvChart data={bars} height={360} legend="SYN" brush />
    </ChartFrame>
    <div className="grid gap-5 lg:grid-cols-2">
      <ChartFrame status="ready" title="Synthetic forecast · 50% and 90% ranges">
        <ComparisonChart spec={{ axis: 'time', series: forecast, formatTime: ms => new Date(ms).toISOString().slice(0, 10) }} height={300} />
      </ChartFrame>
      <ChartFrame status="ready" title="Synthetic open interest by strike">
        <MatrixChart engineData={matrix} title="Open interest" unit="contracts" scale={{ kind: 'sequential' }} height={300} />
      </ChartFrame>
    </div>
    <footer className="flex gap-4 text-sm text-accent-text">
      <a href="/licenses/THIRD_PARTY_NOTICES.md">Third-party notices</a>
      {source && <a href={source}>Source code (AGPL-3.0-only)</a>}
    </footer>
  </main>
)
