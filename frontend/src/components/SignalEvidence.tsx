import { Chip } from './Chip'
import { formatValue, leafText, nodeHeading, observationStamp, triLabel, triTone } from '../lib/tradingSignals'
import type { ConditionNode, Observation } from '../../shared/types/tradingSignals'

export function Tree({ title, node }: { title: string; node: ConditionNode }) {
  return <div>
    <h3 className="mb-1 flex items-center gap-2 font-semibold text-foreground">{title} <Chip
      tone={triTone(node.result)}
      label={triLabel(node.result)}
    /></h3>
    <Node node={node} />
  </div>
}

function Node({ node }: { node: ConditionNode }) {
  if (node.kind === 'metric' || node.kind === 'signal') {
    return (
      <div className="flex items-start gap-2 py-0.5">
        <Chip tone={triTone(node.result)} label={triLabel(node.result)} />
        <div>
          <div className="text-subtle">{node.label}</div>
          <div className="text-muted">
            {leafText(node)}
            {node.observation?.period ? ` · ${observationStamp(node.observation)}` : node.period ? ` · data through ${node.period}` : ''}
            {node.reason ? ` · ${node.reason}` : ''}
          </div>
        </div>
      </div>
    )
  }
  return <div>
    <div className="text-muted">
      {nodeHeading(node)}
    </div>
    <div className="border-l border-edge pl-3">
      {node.children?.map((c, i) => <Node
        key={i}
        node={c}
      />)}
    </div>
  </div>
}

export function Observations({ rows }: { rows: Observation[] }) {
  return <div><h3 className="mb-1 font-semibold text-foreground">Observations used</h3><div className="overflow-x-auto"><table className="w-full text-left">
    <thead className="text-muted">
      <tr>
        <th className="pr-3">Metric</th>
        <th className="pr-3">Value</th>
        <th className="pr-3">Observation</th>
        <th className="pr-3">Source</th>
        <th className="pr-3">Status</th>
        <th>Flags</th>
      </tr>
    </thead>
    <tbody>{rows.map(o => <tr key={o.metric} className="border-t border-edge align-top">
      <td className="pr-3"><div className="text-subtle">{o.label}</div><div className="text-muted">{o.metric}</div></td>
      <td className="pr-3">{formatValue(o.value, o.unit)}</td><td className="pr-3">{observationStamp(o)}</td>
      <td className="pr-3 text-muted">{o.source ?? '—'}</td>
      <td className={`pr-3 ${o.status === 'ok' ? '' : 'text-amber'}`}>{o.status}{o.reason ? `: ${o.reason}` : ''}</td>
      <td className="text-muted">{o.flags.join('; ')}</td></tr>)}</tbody>
  </table></div></div>
}
