import { Link, useSearchParams } from 'react-router-dom'
import CryptoDepth from './CryptoDepth'
import SessionViewer from './SessionViewer'

export default function HeatmapPage() {
  const [query] = useSearchParams()
  const crypto = query.get('source') === 'crypto'
  return <div className="space-y-3">
    <nav aria-label="Heatmap data sources" className="flex flex-wrap gap-3 text-sm text-accent-text">
      <Link aria-current={crypto ? undefined : 'page'} to="/market-depth/sessions/viewer">Depth Archive</Link>
      <Link aria-current={crypto ? 'page' : undefined} to="/market-depth/sessions/viewer?source=crypto&window=1h">Live and historical crypto</Link>
    </nav>
    {crypto ? <CryptoDepth embedded /> : <SessionViewer heading="Heatmap" />}
  </div>
}
