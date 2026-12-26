import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { currentStats } from '../../shared/lib/stats'
import { formatValue } from '../../shared/lib/format'

/** Latest WTI, Brent, Brent–WTI and dollar index readings (the same EIA and Federal Reserve Board series as the spot and dollar pages). */
export function PriceReadings() {
  const loaded = useApi(async (signal) => {
    const [wti, brent, usd] = await Promise.allSettled([
      api.fred('wti_daily', signal), api.fred('brent_daily', signal), api.fred('broad_usd_index_daily', signal),
    ])
    const wtiPoints = wti.status === 'fulfilled' ? wti.value.points : null
    const brentPoints = brent.status === 'fulfilled' ? brent.value.points : null
    const usdPoints = usd.status === 'fulfilled' ? usd.value.points : null
    const wtiByDate = new Map(wtiPoints?.map(point => [point.date, point.value]))
    const spread = wtiPoints && brentPoints ? brentPoints.map(point => {
      const other = wtiByDate.get(point.date)
      return { date: point.date, value: typeof point.value === 'number' && typeof other === 'number' ? point.value - other : null }
    }) : null
    return [
      { label: 'WTI spot', to: '/markets/wti', unit: 'USD/barrel', points: wtiPoints },
      { label: 'Brent spot', to: '/markets/brent', unit: 'USD/barrel', points: brentPoints },
      { label: 'Brent–WTI', to: '/markets/spread', unit: 'USD/barrel', points: spread },
      { label: 'U.S. dollar index', to: '/markets/usd', unit: 'index', points: usdPoints },
    ]
  }, [])
  if (loaded.loading) return <p className="text-xs text-muted">Loading latest prices…</p>
  if (loaded.error || !loaded.data) return <p className="text-xs text-muted">Latest prices unavailable{loaded.error ? `: ${loaded.error}` : ''}.</p>
  return (
    <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
      {loaded.data.map(({ label, to, unit, points }) => {
        const stats = points && currentStats(points)
        return (
          <Link key={label} to={to} className="rounded-lg border border-edge bg-ink/60 px-3 py-2 hover:border-accent/50">
            <span className="block text-[10px] uppercase tracking-wider text-muted">{label}</span>
            <span className="block text-lg font-bold text-white">{stats ? formatValue(stats.value, unit) : points ? 'No data' : 'Temporarily unavailable'}</span>
            <span className="block text-[11px] text-muted">
              {stats ? <>{formatValue(stats.change, unit, true)} on prior day · {stats.date}</> : null}
            </span>
          </Link>
        )
      })}
    </div>
  )
}
