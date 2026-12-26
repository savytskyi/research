import * as React from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { pluginApiVersion, pluginSourceId, type PluginRegistration } from '../../shared/plugins.ts'
import { intradayTimeTicks } from '@savytskyi/charts/core/time'
import { ChartSyncContext, ChartSyncGroup, useChartSyncGroup, useSyncField } from '@savytskyi/charts/sync'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import { ComparisonChart as DatasetComparison } from '@savytskyi/charts/views/ComparisonChart'
import { ContractSelection, get as readDepthHistory } from '../sections/market-depth/HistorySelection'
import { CoverageCalendar } from '../sections/market-depth/CoverageCalendar'
import { useDepthPreferences, useDepthTimeZone } from '../sections/market-depth/useDepthPreferences'
import { LoadingState, ErrorState, NoData, RefreshStatus } from '../components/LoadingState'
import { useApi } from '../hooks/useApi'
import { useReadStore } from '../hooks/useChartRead'
import { PageHeader } from '../components/PageHeader'
import { PhysicalPanel, SourceLink } from '../components/PhysicalEvidence'
import { TimeSeriesChart } from '../components/TimeSeriesChart'
import { NgaMap } from '../components/NgaMap'
import { useTheme } from '../hooks/useTheme'
import { withBase } from '../lib/basePath'
import { fetchJson, postJson } from '../lib/http'
import { canAcknowledge, READ_AFTER_MS } from '../lib/chartReads'
import { pluginApi, usePlugins } from './context'

type PluginProps = {
  id: string
  theme: string
  role: 'viewer' | 'admin'
  /** What a contextual slot describes, such as the instrument and timeframe of a chart. */
  context?: Record<string, unknown>
}

const ComparisonChart = React.lazy(() => import('../sections/crypto/ResearchChart').then(module => ({ default: module.ResearchChart })))
const DepthHeatmap = React.lazy(() => import('../sections/market-depth/HistoricalHeatmap'))
const Chart = React.lazy(() => import('@savytskyi/charts').then(module => ({ default: module.ConfiguredDatasetChart })))

function host(plugin: string) {
  const path = (resource: string) => {
    if (!/^\/[A-Za-z0-9_./-]+(?:\?.*)?$/.test(resource) || resource.split('?')[0].split('/').some(part => part === '.' || part === '..')) {
      throw new Error('Invalid plugin resource')
    }
    return `${pluginApi}/${plugin}/data${resource}`
  }
  return {
    apiVersion: pluginApiVersion, React, Chart, ComparisonChart, LoadingState, ErrorState, NoData, RefreshStatus, Link,
    useApi, PageHeader, PhysicalPanel, SourceLink, TimeSeriesChart, NgaMap, useSearchParams, PluginSlot,
    charts: { ComparisonChart: DatasetComparison, RowsChart, intradayTimeTicks, ChartSyncContext, ChartSyncGroup, useChartSyncGroup, useSyncField },
    depth: { Heatmap: DepthHeatmap, ContractSelection, CoverageCalendar, useDepthPreferences, useDepthTimeZone, get: readDepthHistory },
    get: <T,>(resource: string, signal?: AbortSignal) => fetchJson<T>(path(resource), { signal }),
    post: <T,>(resource: string, body: unknown, signal?: AbortSignal) => postJson<T>(path(resource), body, { signal }),
  }
}

type PluginModule = {
  activate: (sdk: ReturnType<typeof host>) => {
    pages?: Record<string, React.ComponentType<PluginProps>>
    panels?: Record<string, React.ComponentType<PluginProps>>
  }
}
const modules = new Map<string, Promise<ReturnType<PluginModule['activate']>>>()

function load(pluginId: string, release: string) {
  const key = `${pluginId}/${release}`
  const existing = modules.get(key)
  if (existing) return existing
  const url = withBase(`${pluginApi}/${pluginId}/bundle/${release}`)
  const pending = import(/* @vite-ignore */ url).then((module: PluginModule) => module.activate(host(pluginId)))
  modules.set(key, pending)
  void pending.catch(() => modules.delete(key))
  return pending
}

class PluginErrorBoundary extends React.Component<{ children: React.ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed ? <ErrorState message="The plugin could not render this view." hint="" /> : this.props.children
  }
}

function Contribution({ plugin, id, type, context }: {
  plugin: PluginRegistration; id: string; type: 'pages' | 'panels'; context?: PluginProps['context']
}) {
  const { theme } = useTheme()
  const { role, read } = usePlugins()
  const { id: pluginId, revision: release } = plugin
  const [state, setState] = React.useState<{ component?: React.ComponentType<PluginProps>; failed?: boolean }>({})
  const [displayed, setDisplayed] = React.useState<string>()
  const [visible, setVisible] = React.useState(false)
  useReadStore()
  const eligible = canAcknowledge()
  const ref = React.useRef<HTMLDivElement>(null)
  React.useEffect(() => {
    let active = true
    void load(pluginId, release).then(
      module => { if (active) setState({ component: module[type]?.[id], failed: !module[type]?.[id] }) },
      () => { if (active) setState({ failed: true }) },
    )
    return () => {
      active = false
    }
  }, [pluginId, release, id, type])
  const revision = plugin.updates[id]
  React.useEffect(() => {
    if (type === 'pages' && state.component && role && revision) setDisplayed(previous => previous ?? revision)
  }, [state.component, revision, role, type])
  React.useEffect(() => {
    const element = ref.current
    if (type !== 'pages' || !element || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver(([entry]) => setVisible(entry.isIntersecting))
    observer.observe(element)
    return () => observer.disconnect()
  }, [state.component, role, type])
  React.useEffect(() => {
    if (!visible || !eligible || !displayed) return
    const timer = setTimeout(() => {
      if (canAcknowledge()) read(pluginSourceId(pluginId, id), displayed)
    }, READ_AFTER_MS)
    return () => clearTimeout(timer)
  }, [displayed, visible, eligible, id, pluginId, read])
  const View = state.component
  if (state.failed) return <ErrorState message="The plugin frontend could not load." hint="" />
  if (!View || !role) return <LoadingState compact label="Loading plugin…" />
  return <div ref={ref}>
    <PluginErrorBoundary><React.Suspense fallback={<LoadingState compact label="Loading plugin view…" />}>
      <View id={id} role={role} theme={theme} context={context} />
    </React.Suspense></PluginErrorBoundary>
  </div>
}

export function PluginPage({ contribution }: { contribution?: { pluginId: string; pageId: string } }) {
  const params = useParams()
  const { pluginId, pageId } = contribution ?? params
  const { plugins, loaded, role } = usePlugins()
  const plugin = plugins.find(entry => entry.id === pluginId && entry.pages.some(page => page.id === pageId))
  if (!loaded) return <LoadingState />
  if (!role) return <ErrorState message="Plugins are disabled on this installation." hint="" />
  if (!plugin || !pageId) return <NoData label="This plugin page is unavailable." />
  return <Contribution key={`${plugin.id}:${plugin.revision}:${pageId}`} plugin={plugin} id={pageId} type="pages" />
}

export function PluginSlot({ slot, context }: { slot: string; context?: PluginProps['context'] }) {
  const { plugins } = usePlugins()
  return <>{plugins.flatMap(plugin => plugin.panels.filter(item => item.slot === slot).map(item =>
    <Contribution key={`${plugin.id}:${plugin.revision}:${item.id}`} plugin={plugin} id={item.id} type="panels" context={context} />,
  ))}</>
}
