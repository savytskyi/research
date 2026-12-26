import { Link } from 'react-router-dom'
import { useSourceFreshness } from '../hooks/useSourceFreshness'
import { collectionText, freshnessFields, freshnessSummary, resolveSources } from '../lib/sourceFreshness'
import { changeTitle, chartRevision } from '../lib/changeIndicators'
import { summarizeChanges } from '../lib/changeSummary'
import { useChartRead } from '../hooks/useChartRead'
import { ChangeDot } from './ChangeDot'

/**
 * Compact, expandable freshness line for a chart or section: last data change, data through, last and next
 * expected publication, plus our collection schedule. `sources` are config/data_sources.json ids, primary first;
 * `catalog` names energy catalog / provider sources (e.g. 'GIE AGSI') resolved to ids by the server.
 * `inputs` instead of `sources`: the inputs of a study built by hand (research runs), shown on the line but never
 * given a change dot, since new input data does not change what the study shows until it is rerun.
 */
/** ``dataThrough`` (optional): the latest observation of the data the chart itself shows, when a source's own probe cannot
 *  report one; it replaces only the summary's "Data through" and is labelled as the chart's own date. */
/** ``updated`` (optional): the page's own collector success time for the summary's "Updated"; '' omits "Updated". */
export function DataFreshness({ sources = [], catalog = [], inputs, className = '', dataThrough, updated }: {
  sources?: string[];
  catalog?: string[];
  inputs?: string[];
  className?: string;
  dataThrough?: string;
  updated?: string
}) {
  const data = useSourceFreshness()
  const tracked = !inputs
  const revision = chartRevision(data, tracked ? sources : [], tracked ? catalog : [])
  // Read tracking: the chart (this line's parent) counts as viewed after ~2 s on screen in the active tab.
  const { ref, unread } = useChartRead<HTMLDetailsElement>(tracked ? sources : [], tracked ? catalog : [], revision, data !== undefined)
  if (inputs) sources = inputs
  if (data === undefined) return null
  const now = Date.now()
  const ids = resolveSources(data, sources, catalog)
  const known = ids.map((id) => data?.sources[id]).filter((item) => item != null)
  const primary = known[0]
  return (
    <details ref={ref} data-print-closed className={`group text-[11px] leading-snug text-muted ${className}`}>
      <summary className="cursor-pointer list-none select-none hover:text-subtle [&::-webkit-details-marker]:hidden">
        <span aria-hidden className="mr-1 inline-block transition-transform group-open:rotate-90">›</span>
        {unread.length ? <ChangeDot title={changeTitle(revision)} className="mr-1.5" summary={() => summarizeChanges(data, unread)} /> : null}
        {primary ? freshnessSummary(dataThrough ? { ...primary, data_through: dataThrough } : primary, now, updated) : 'Freshness: Unknown'}
        {known.length > 1 ? <span> · +{known.length - 1} source{known.length > 2 ? 's' : ''}</span> : null}
      </summary>
      <div className="mt-1 space-y-2 border-l border-edge pl-3">
        {known.length ? known.map((source) => (
          <div key={source.id}>
            <div className="text-muted">
              {source.url ? <a className="hover:text-accent-text" href={source.url} target="_blank" rel="noreferrer">{source.name}</a> : source.name}
              {source.publisher ? <span> · {source.publisher}</span> : null}
            </div>
            <dl className="grid grid-cols-[max-content_1fr] gap-x-3">
              {freshnessFields(source, now).map((field) => (
                <div key={field.label} className="contents" title={field.title}>
                  <dt>{field.label}</dt>
                  <dd className="text-subtle">{field.value}</dd>
                </div>
              ))}
            </dl>
            <div className="mt-0.5">Official release: {source.release ?? 'Unknown'}</div>
            <div>{collectionText(source, now)}</div>
          </div>
        )) : <div>{data === null ? 'Source status unavailable.' : `No source status for ${[...sources, ...catalog].join(', ') || 'this chart'}.`}</div>}
        <div><Link className="hover:text-accent-text" to="/data-sources">All sources →</Link></div>
      </div>
    </details>
  )
}
