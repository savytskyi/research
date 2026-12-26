import { PageHeader } from '../components/PageHeader'
import { Link, Navigate, useParams } from 'react-router-dom'
import { useSourceFreshness } from '../hooks/useSourceFreshness'
import { useReadStore } from '../hooks/useChartRead'
import { ChangeDot } from '../components/ChangeDot'
import { ResearchLogo } from '../components/ResearchLogo'
import { entryLink, entryPages, entryVisible, type Entry, type NavArea } from '../config/navigation'
import { areaLink, areaNode, entryNode } from '../components/NavShell'
import { nodeChanged, nodeUnreadSources, type ChangeNode, type ReadState } from '../lib/changeIndicators'
import { summarizeChanges } from '../lib/changeSummary'
import { liveCharts } from '../lib/chartReads'
import { usePluginChanges, usePlugins } from '../plugins/context'
import { relative } from '../lib/dataSources'
import { resolveSources } from '../lib/sourceFreshness'
import type { SourceFreshnessResponse, SourceHealth } from '../../shared/types/dataSources'

type Catalog = { groups: Record<string, string[]> } | null

// Health states that mean the page may show old data (lib/sourceHealth.ts labels them on Data Sources).
const PROBLEM: Partial<Record<SourceHealth, string>> = {
  failed: 'failed', credentials: 'needs credentials', missed: 'missed release', overdue: 'overdue', frozen: 'frozen'
}

/** Newest data change among the entry's sources, and sources whose collection needs attention. */
function entryFreshness(data: SourceFreshnessResponse | null | undefined, area: NavArea, entry: Entry) {
  let latest: string | null = null
  const problems: string[] = []
  const ids = [...new Set(entryPages(area, entry).flatMap((leaf) => leaf.sources))]
  for (const id of resolveSources(data ?? null, ids)) {
    const source = data?.sources[id]
    if (!source) continue
    if (source.last_updated && (!latest || Date.parse(source.last_updated) > Date.parse(latest))) latest = source.last_updated
    const problem = source.health ? PROBLEM[source.health] : undefined
    if (problem) problems.push(`${source.name}: ${problem}`)
  }
  return { latest, problems, sources: ids.length }
}

function Dot({ node, label, freshness, reads }: {
  node: ChangeNode;
  label: string;
  freshness: SourceFreshnessResponse | null | undefined;
  reads: ReadState | null | undefined
}) {
  return nodeChanged(freshness, reads, node, liveCharts)
    ? <ChangeDot
      className="ml-1.5"
      title={`New or revised data in ${label}`}
      summary={() => summarizeChanges(
        freshness,
        nodeUnreadSources(
          freshness,
          reads,
          node,
          liveCharts
        )
      )}
    />
    : null
}

function AreaLanding({ area, catalog }: { area: NavArea; catalog: Catalog }) {
  const { freshness, reads } = usePluginChanges(useSourceFreshness(), useReadStore())
  return (
    <div className="space-y-6">
      <PageHeader title={area.label} subtitle={area.summary} />
      {area.sections.map((section) => {
        const visible = section.entries.filter((entry) => entryVisible(entry, catalog))
        if (!visible.length) return null
        return (
          <section key={section.id} className="rounded-xl border border-edge bg-panel p-4">
            {area.sections.length > 1 ? <h2 className="mb-3 font-semibold text-white">{section.label}</h2> : null}
            <ul className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
              {visible.map((entry) => {
                const { latest, problems, sources } = entryFreshness(freshness, area, entry)
                return (
                  <li key={entry.id}>
                    <Link
                      to={entryLink(
                        area,
                        entry
                      )}
                      className="block h-full rounded-lg border border-edge/70 px-3 py-2.5 hover:border-accent/50 hover:bg-white/[0.02]"
                    >
                      <span className="flex items-center text-sm font-semibold text-foreground">
                        {entry.label}
                        <Dot node={entryNode(area, entry, 'wti')} label={entry.label} freshness={freshness} reads={reads} />
                      </span>
                      <span className="mt-1 block text-xs leading-5 text-muted">{entry.description}</span>
                      {entry.kind === 'subject' && entry.blocks.length > 1 ? (
                        <span className="mt-1.5 block text-[10px] leading-4 text-muted">{entry.blocks.map((block) => block.title).join(' · ')}</span>
                      ) : null}
                      {sources ? (
                        <span className="mt-1.5 block text-[10px] text-muted">
                          {latest ? `Data changed ${relative(latest)}` : freshness ? 'No data change recorded' : ''}
                          {problems.length ? <span
                            className="ml-2 text-amber"
                            title={problems.join('\n')}
                          >
                            {problems.length === 1 ? problems[0] : `${problems.length} sources need attention`}
                          </span> : null}
                        </span>
                      ) : null}
                    </Link>
                  </li>
                )
              })}
            </ul>
          </section>
        )
      })}
    </div>
  )
}

function AllAreas({ catalog }: { catalog: Catalog }) {
  const { navigation } = usePlugins()
  const { freshness, reads } = usePluginChanges(useSourceFreshness(), useReadStore())
  return (
    <div className="space-y-6">
      <div>
        <ResearchLogo />
        <h1 className="text-page mt-1 font-semibold text-foreground">All areas</h1>
      </div>
      <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {navigation.allAreas.filter(area => !area.base).map((area) => (
          <li key={area.id}>
            <Link to={areaLink(area)} className="block h-full rounded-xl border border-edge bg-panel p-4 hover:border-accent/50">
              <span className="flex items-center font-semibold text-white">
                {area.label}
                <Dot node={areaNode(area, catalog, 'wti')} label={area.label} freshness={freshness} reads={reads} />
              </span>
              <span className="mt-1 block text-xs leading-5 text-muted">{area.summary}</span>
              <span className="mt-2 block text-[11px] text-muted">{area.sections.map((section) => section.label).join(' · ')}</span>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** /desk and /desk/:area: area landings for the subject-led navigation; `area` for an area outside /desk (sections/). */
export function DeskLandingPage({ catalog, area: given }: { catalog: Catalog; area?: NavArea }) {
  const { area: id } = useParams()
  const { navigation } = usePlugins()
  if (given) return <AreaLanding area={given} catalog={catalog} />
  if (!id) return <AllAreas catalog={catalog} />
  const area = navigation.areaAt(`/desk/${id}`)
  return area ? <AreaLanding area={area} catalog={catalog} /> : <Navigate to="/desk" replace />
}
