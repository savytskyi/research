import { fetchJson } from '../lib/http.ts'
import { useState } from 'react'
import type { NgaSecurityResponse } from '../../shared/types/nga'
import { useApi } from '../hooks/useApi'
import { SourceLink } from './PhysicalEvidence'
import { ngaRegions } from '../lib/nga'
import { NgaMap } from './NgaMap'
import { DataFreshness } from './DataFreshness'
export function NgaSecurity() {
  const [region,setRegion]=useState('all'),[page,setPage]=useState(0),[showMap,setShowMap]=useState(false),[selected,setSelected]=useState('')
  const {data,error,loading}=useApi(async(signal)=>{
    return fetchJson<NgaSecurityResponse>(`/api/physical/nga-security?region=${encodeURIComponent(region)}&page=${page}`, { signal, failure: 'NGA security data unavailable' })
  },[region,page])
  return <div className="space-y-3 rounded border border-edge p-3">
    <h3 className="font-semibold">Official NGA security reports and historical incidents</h3>
    <DataFreshness sources={['nga']} />
    <p className="text-sm text-muted">NGA discontinued ASAM updates on June 30, 2024. These archived reports describe historical incidents; they are
      separate from the active SMAPS warnings above. No current operating condition or supply loss is inferred.</p>
    {loading?<p className="text-xs text-muted">Loading historical NGA data…</p>:null}
    {error || data?.error?<p role="alert" className="text-sm text-amber-200">{error || data?.error}</p>:null}
    {data?.security?<p className="text-xs text-muted">Archive collection: {data.security.status} · {data.security.detail} · Verified: {data.security.verified_at} · Latest ONI report in NGA catalog: {data.security.latest_oni_report || 'unknown'} (publication date; retrieval does not renew it).</p>:null}
    {data && !data.error?<>
      <label className="text-xs">Historical incident region <select
        value={region}
        onChange={e=>{
          setRegion(e.target.value)
          setPage(0)
          setSelected('')
        }}
        className="ml-2 rounded border border-edge bg-panel p-2"
      >
        <option value="all">All monitored regions</option>
        {data.regions.map(r=><option
          key={r.id}
          value={r.id}
        >
          {r.name}
        </option>)}
      </select></label>
      <div className="flex flex-wrap items-center gap-3 text-xs">
        <button
          type="button"
          disabled={loading || data.page===0}
          onClick={()=>setPage(data.page-1)}
          className="rounded border border-edge p-2 disabled:opacity-40"
        >Previous page</button>
        <span>{data.total} historical incidents · Page {data.page+1} / {Math.max(
          1,
          Math.ceil(data.total/data.pageSize)
        )}</span>
        <button
          type="button"
          disabled={loading || (data.page+1)*data.pageSize>=data.total}
          onClick={()=>setPage(data.page+1)}
          className="rounded border border-edge p-2 disabled:opacity-40"
        >Next page</button>
        <button
          type="button"
          onClick={()=>setShowMap(v=>!v)}
          className="rounded border border-edge p-2"
        >{showMap?'Hide':'Show'} historical incident map</button>
      </div>
      {showMap?<NgaMap rows={data.incidents} assets={[]} selected={selected} onSelect={setSelected}/>:null}
      <div className="max-h-[600px] space-y-2 overflow-auto">
        {data.incidents.map(row=><article
          key={row.record_id}
          className="rounded border border-edge p-3 text-xs"
        >
          <h4 className="font-semibold">{row.warning_identifier} · Occurred {row.occurred_on || 'unknown'}</h4>
          <p>{row.warning_category} · {row.vessel_description} · {ngaRegions(row).map(r=>r.name).join(' · ')}</p>
          <p className="my-2 whitespace-pre-wrap">
            {row.original_text}
          </p>
          <p className="text-muted">{row.text_precision} · Historical report, not independently verified · Market impact unestablished</p>
          <SourceLink
            url={row.source_url}
            label="Original NGA archive ↗"
          />
        </article>)}
      </div>
      <details>
        <summary className="cursor-pointer text-sm text-accent-text">Latest reports available in NGA’s official catalog</summary>
        <ul className="space-y-2 text-xs">
          {data.reports.map(row=><li key={row.record_id}>{row.source} · {row.title} · Published: {row.published_on || 'not provided'} · <SourceLink url={row.source_url}/></li>)}
        </ul>
      </details>
    </>:null}
  </div>
}
