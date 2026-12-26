import { Link } from 'react-router-dom'
import type { ResearchAction, ResearchContext } from '../lib/researchActions.ts'
import { researchLink } from '../lib/quantlabResearch.ts'
import { usePlugins } from '../plugins/context'
import { PluginSlot } from '../plugins/PluginView'

const slot = 'subject.quantlab.actions'

/** Links from a chart to research on what it shows. Plugins add theirs through the `subject.quantlab.actions` slot. */
export function ResearchActions({ context, actions = [] }: { context: ResearchContext; actions?: ResearchAction[] }) {
  const { plugins } = usePlugins()
  if (!actions.length && !plugins.some(plugin => plugin.panels.some(panel => panel.slot === slot))) return null
  return <nav aria-label="Research actions" className="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-xs">
    <span className="text-muted">Research</span>
    {actions.map(action => <Link key={action.label} className="text-accent-text hover:underline" to={researchLink(action.config)}>{action.label}</Link>)}
    <PluginSlot slot={slot} context={context} />
  </nav>
}
