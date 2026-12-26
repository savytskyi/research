import { classTone } from '../../lib/tradingSignals'
import { CLASS_SHORT, CLASS_TONE, GROUP_LABEL } from '../../lib/signalResearch'
import type { Group, ResearchReport } from '../../types/signalResearch'
import { Chip } from '../../components/Chip'
import { Panel } from '../../components/ResearchPanel'

import { TierBadge } from './TierBadge'

// Out-of-sample ---------------------------------------------------------------------------------------------------------
export function OutOfSample({ r }: { r: ResearchReport }) {
  const p = r.prospective
  const currentDigest = r.current_registry_digest ?? (r.registry_current ? r.registry_digest : undefined)
  const transitionLabels = { triggered: 'Direct trigger', candidate: 'Candidate activation', confirmed: 'Confirmation' }
  return (
    <Panel bodyClassName="p-4"
      inputs={[
        'pricing',
        'eia_weekly',
        'cftc_cot'
      ]}
      title="Out-of-sample validation (prospective, live evaluations only)"
      aside={<TierBadge tier="prospective" />}
    >
      <div className="space-y-2 text-xs">
        <p className="text-subtle">Live evaluations provide out-of-sample observations for the registry that produced them.
          Historical reconstructions use thresholds chosen with knowledge of that history.</p>
        {!p.available ? <p className="text-amber">Live history unavailable. {p.reason}</p>
          : !p.counts_by_registry ? <p className="text-amber">Refresh the research report to see live counts by registry.</p> : <>
          <p>{p.evaluations} stored live evaluations, {p.first?.slice(0, 16).replace('T', ' ') ?? '—'} → {p.last?.slice(0, 16).replace('T', ' ') ?? '—'} UTC.
            Listed CL settlements cover {p.listed_sessions} sessions ({p.listed_first ?? '—'} → {p.listed_last ?? '—'}).</p>
          <p className="text-muted">{p.note}</p>
          {p.history_truncated && <p className="text-amber">Live history is truncated to the latest {p.history_limit.toLocaleString()} entry transitions.
            Counts cover those rows only.</p>}
          {p.events.length === 0 ? <p className="text-muted">No live entry transitions recorded.</p> : <>
            <div className="overflow-x-auto">
              <table className="w-full text-left" aria-label="Live counts by registry">
                <thead className="text-muted">
                  <tr>
                    <th className="pr-3">Stored registry</th>
                    <th className="pr-3">Entry transitions</th>
                    <th className="pr-3">Candidate activations</th>
                    <th className="pr-3">Confirmations</th>
                    <th>Unique episodes</th>
                  </tr>
                </thead>
                <tbody>{Object.entries(p.counts_by_registry).map(([digest, counts]) => (
                  <tr key={digest} className="border-t border-edge">
                    <th scope="row" className="pr-3 font-normal"><code title={digest}>{digest.slice(0, 12)}</code>
                      {' '}{digest === currentDigest ? 'Current registry' : currentDigest ? 'Different from current registry' : 'Stored registry'}</th>
                    <td className="pr-3">{counts.transitions}</td>
                    <td className="pr-3">{counts.candidate_activations}</td>
                    <td className="pr-3">{counts.confirmations}</td>
                    <td>{counts.episodes}</td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left" aria-label="Live entry transitions">
                <thead className="text-muted">
                  <tr>
                    <th className="pr-3">Rule</th>
                    <th className="pr-3">Evaluated (UTC)</th>
                    <th className="pr-3">Stored registry</th>
                    <th className="pr-3">Transition</th>
                    <th className="pr-3">Episode start</th>
                    <th className="pr-3">CL sessions since</th>
                    <th>Horizons matured</th>
                  </tr>
                </thead>
                <tbody>{p.events.map(e => <tr key={`${e.evaluation_id}:${e.signal_id}`} className="border-t border-edge">
                  <td className="pr-3">{e.signal_id}</td>
                  <td className="pr-3">{e.evaluated_at.slice(0, 16).replace('T', ' ')}</td>
                  <td className="pr-3"><code title={e.registry_digest}>{e.registry_digest.slice(0, 12)}</code></td>
                  <td className="pr-3">{transitionLabels[e.transition]}</td>
                  <td className="pr-3">{e.episode_start ? 'Yes' : 'No'}</td>
                  <td className="pr-3">{e.sessions_after}</td>
                  <td>{e.matured.length ? e.matured.join(', ') : 'none'}</td>
                </tr>)}</tbody>
              </table>
            </div>
          </>}
        </>}
      </div>
    </Panel>
  )
}

// Priorities --------------------------------------------------------------------------------------------------------------
export function Priorities({ r }: { r: ResearchReport }) {
  const groups: Group[] = ['further_testing', 'weak_or_inconsistent', 'cannot_evaluate']
  return <>
    <Panel bodyClassName="p-4" inputs={['pricing', 'eia_weekly', 'cftc_cot']} title="Ranking for further investigation" aside="research effort, not trading">
      <p className="mb-2 text-xs text-muted">{r.ranking.method}</p>
      {r.validation && <p className="mb-2 text-xs text-amber">This is the first ranking method, kept for comparison. The robustness tab ranks the same rules after multiple-testing,
        clustered intervals and sensitivity checks; use that one.</p>}
      <div className="overflow-x-auto"><table className="w-full min-w-[900px] text-left text-xs">
        <thead className="text-muted"><tr>
          <th className="pr-3">#</th>
          <th className="pr-3">Rule</th>
          <th className="pr-3">Score</th>
          {Object.keys(r.ranking.weights).map(k => <th
            key={k}
            className="pr-3"
          >
            {k.replace(
              '_',
              ' '
            )}
          </th>)}
          <th className="pr-3">Group</th>
          <th>Why</th>
        </tr></thead>
        <tbody>{r.ranking.items.map(x => <tr key={x.id} className="border-t border-edge align-top">
          <td className="pr-3">
            {x.rank}
          </td>
          <td className="pr-3"><Chip
            tone={classTone(x.classification)}
            label={x.classification}
          /> <span className="text-foreground">
              {x.id}
            </span></td>
          <td className="pr-3 font-semibold">{x.score.toFixed(2)}</td>
          {Object.keys(r.ranking.weights).map(k => <td key={k} className="pr-3 text-muted">{(x.components[k] ?? 0).toFixed(2)}</td>)}
          <td className="pr-3">{GROUP_LABEL[x.group]}</td>
          <td className="text-muted">{x.why}</td>
        </tr>)}</tbody></table></div>
    </Panel>
    <div className="grid gap-4 lg:grid-cols-3">
      {groups.map(g => <Panel bodyClassName="p-4" inputs={['pricing', 'eia_weekly', 'cftc_cot']} key={g} title={`${GROUP_LABEL[g]} (${r.groups[g]?.length ?? 0})`}>
        <ul className="space-y-1 text-xs">{(r.groups[g] ?? []).map(id => <li key={id}><span className="text-foreground">{id}</span>
          <div className="text-muted">{r.ranking.items.find(x => x.id === id)?.why}</div></li>)}</ul>
        {!(r.groups[g]?.length) && <p className="text-xs text-muted">None.</p>}
      </Panel>)}
    </div>
    <Panel bodyClassName="p-4" inputs={['pricing', 'eia_weekly', 'cftc_cot']} title="Data collection gaps worth fixing">
      <div className="overflow-x-auto"><table className="w-full min-w-[800px] text-left text-xs">
        <thead className="text-muted">
          <tr>
            <th className="pr-3">Source</th>
            <th className="pr-3">Class</th>
            <th className="pr-3">Rules affected</th>
            <th>Fix</th>
          </tr>
        </thead>
        <tbody>
          {r.gaps.map(g => <tr
            key={g.source}
            className="border-t border-edge align-top"
          >
            <td className="pr-3 text-subtle">
              {g.label}
              <div className="text-muted">
                {g.limitation}
              </div>
            </td>
          <td className="pr-3">
              <Chip
                tone={CLASS_TONE[g.cls]}
                label={CLASS_SHORT[g.cls]}
              />
            </td>
            <td className="pr-3">
              {g.rules.length}
              <div className="text-muted">
                {g.rules.join(', ')}
              </div>
            </td>
          <td className="text-muted">{g.fix ?? '—'}</td>
          </tr>)}
        </tbody>
      </table></div>
    </Panel>
  </>
}

// Robustness --------------------------------------------------------------------------------------------------------------
