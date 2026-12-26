import { PageHeader } from '../components/PageHeader'
import { Link } from 'react-router-dom'
import { useSourceFreshness } from '../hooks/useSourceFreshness'
import { useReadStore } from '../hooks/useChartRead'
import { ChangeDot } from '../components/ChangeDot'
import { entryVisible, type Catalog, type NavArea } from '../config/navigation'
import { areaLink, areaNode } from '../components/NavShell'
import { nodeChanged, nodeUnreadSources, type ChangeNode } from '../lib/changeIndicators'
import { summarizeChanges } from '../lib/changeSummary'
import { liveCharts } from '../lib/chartReads'
import type { AssetSection, Market } from '../sections/types'
import { hasSelector } from '../sections/registry'

const areaCoverage = (area: NavArea, catalog: Catalog) =>
  area.sections.flatMap((section) => section.entries.filter((entry) => entryVisible(entry, catalog)).map((entry) => entry.label))

/** What a market covers: its areas, or for a market with one area, its pages. */
function coverage(market: Market, catalog: Catalog) {
  if (market.areas.length > 1) return market.areas.map((area) => area.label)
  return market.areas.flatMap((area) => areaCoverage(area, catalog))
}

type Card = { id: string; label: string; to: string; summary: string; coverage: string[]; node: ChangeNode }

/**
 * A primary section's landing page (/commodities, /equities, /macro, /crypto): its markets, or the areas of its only
 * market, and related pages.
 */
export function SectionLandingPage({ section, catalog }: { section: AssetSection; catalog: Catalog }) {
  const freshness = useSourceFreshness()
  const reads = useReadStore()
  const cards: Card[] = hasSelector(section)
    ? section.markets.map((market) => ({ id: market.id, label: market.label, to: market.home, summary: market.summary, coverage: coverage(market, catalog),
      node: { children: market.areas.map((area) => areaNode(area, catalog, 'wti')) } }))
    : (section.markets[0]?.areas ?? []).map((area) => ({ id: area.id, label: area.label, to: areaLink(area), summary: area.summary,
      coverage: areaCoverage(area, catalog), node: areaNode(area, catalog, 'wti') }))
  return (
    <div className="space-y-6">
      <PageHeader title={section.label} subtitle={section.summary} />
      {cards.length ? (
        <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3" aria-label={`${section.label} pages`}>
          {cards.map((card) => (
            <li key={card.id}>
              <Link to={card.to} className="block h-full rounded-xl border border-edge bg-panel p-4 hover:border-accent/50">
                <span className="flex items-center font-semibold text-white">
                  {card.label}
                  {nodeChanged(freshness, reads, card.node, liveCharts)
                    ? <ChangeDot
                      className="ml-1.5"
                      title={`New or revised data in ${card.label}`}
                      summary={() => summarizeChanges(
                        freshness,
                        nodeUnreadSources(
                          freshness,
                          reads,
                          card.node,
                          liveCharts
                        )
                      )}
                    />
                    : null}
                </span>
                <span className="mt-1 block text-xs leading-5 text-muted">{card.summary}</span>
                <span className="mt-2 block text-[11px] text-muted">{card.coverage.join(' · ')}</span>
              </Link>
            </li>
          ))}
        </ul>
      ) : (
        <p className="rounded-xl border border-dashed border-edge px-4 py-5 text-sm text-muted">No {section.label.toLowerCase()} data is collected yet.</p>
      )}
      {section.related?.length ? (
        <section className="rounded-xl border border-edge bg-panel p-4">
          <h2 className="mb-3 text-sm font-semibold text-white">Related pages available now</h2>
          <ul className="grid gap-2 md:grid-cols-2">
            {section.related.map((item) => (
              <li key={item.to}>
                <Link to={item.to} className="block h-full rounded-lg border border-edge/70 px-3 py-2.5 hover:border-accent/50">
                  <span className="block text-sm font-semibold text-foreground">{item.label}</span>
                  <span className="mt-1 block text-xs leading-5 text-muted">{item.description}</span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  )
}
