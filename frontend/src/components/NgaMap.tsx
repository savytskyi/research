import { useEffect, useMemo, useState } from 'react'
import type { PhysicalRow } from '../../shared/types/physical'
import { allPositions, geometryPath, loadNgaBasemap, ngaGeometry, type FeatureCollection, type NgaAsset } from '../lib/ngaGeo'

type View = { x: number; y: number; width: number; height: number }
const world: View={x:-180,y:-85,width:360,height:170}
export function NgaMap({ rows, assets, selected, onSelect, labels }: {
  rows: PhysicalRow[]
  assets: NgaAsset[]
  selected: string
  onSelect: (id: string) => void
  labels?: { fit: string; error: string; aria: string; title: string; caption: string; focus: string; all: string }
}) {
  const [land,setLand]=useState<FeatureCollection>({type:'FeatureCollection',features:[]})
  const [error,setError]=useState('')
  const [custom,setCustom]=useState<(View & {selection:string}) | null>(null)
  useEffect(()=>{
    let active=true
    loadNgaBasemap().then(v=>{
      if(active)setLand(v)
    }).catch(e=>{
      if(active)setError(e instanceof Error?e.message:'Basemap unavailable')
    })
    return ()=>{
      active=false
    }
  },[])
  const features=useMemo(()=>rows.flatMap(row=>ngaGeometry(row).features.map(feature=>({row,feature}))),[rows])
  const fit=useMemo(()=>{
    const points=features.filter(f=>!selected || f.row.record_id===selected).flatMap(f=>allPositions(f.feature.geometry))
    if (!points.length) return world
    const xs=points.map(p=>p[0]),ys=points.map(p=>-p[1])
    const west=Math.min(...xs),east=Math.max(...xs),north=Math.min(...ys),south=Math.max(...ys)
    if (east-west>330)return world
    const width=Math.max(2,(east-west)*1.25),height=Math.max(1,(south-north)*1.25,width/2)
    return {x:(west+east-width)/2,y:(north+south-height)/2,width,height}
  },[features,selected])
  const view=custom?.selection===selected ? custom : fit
  const shift=(dx:number,dy:number)=>setCustom({
    ...view,
    selection:selected,
    x:view.x+dx*view.width,
    y:Math.max(
      -90,
      Math.min(
        90-view.height,
        view.y+dy*view.height
      )
    )
  })
  const zoom=(factor:number)=>{
    const width=Math.max(0.1,Math.min(360,view.width*factor)),height=Math.max(0.05,Math.min(180,view.height*factor))
    setCustom({selection:selected,x:view.x+(view.width-width)/2,y:view.y+(view.height-height)/2,width,height})
  }
  const landPaths=useMemo(()=>land.features.map(f=>geometryPath(f.geometry)),[land])
  const control=(name:string,click:()=>void)=> <button key={name} type="button" className="rounded border border-edge px-3 py-1" onClick={click}>{name}</button>
  return <div className="space-y-3 rounded border border-edge p-3">
    <div className="flex flex-wrap gap-2 text-xs">
      {control(
        'Zoom in',
        ()=>zoom(0.5)
      )}
      {control(
        'Zoom out',
        ()=>zoom(2)
      )}
      {control(
        'West',
        ()=>shift(
          -0.2,
          0
        )
      )}
      {control(
        'East',
        ()=>shift(
          0.2,
          0
        )
      )}
      {control(
        'North',
        ()=>shift(
          0,
          -0.2
        )
      )}
      {control(
        'South',
        ()=>shift(
          0,
          0.2
        )
      )}
      {control(
        labels?.fit ?? 'Fit warnings',
        ()=>{
          setCustom(null)
          onSelect('')
        }
      )}
      {control(
        'World',
        ()=>setCustom({
          ...world,
          selection:selected
        })
      )}
    </div>
    {error?<p role="status" className="text-xs text-amber-200">{error}. {labels?.error ?? 'Warning geometry remains available.'}</p>:null}
    <svg
      viewBox={`${view.x} ${view.y} ${view.width} ${view.height}`}
      role="img"
      aria-label={labels?.aria ?? 'NGA maritime warning map with coastlines and oil infrastructure'}
      className="h-[360px] w-full rounded bg-ink"
      preserveAspectRatio="xMidYMid meet"
    >
      <title>{labels?.title ?? 'NGA warnings: amber areas and tracks, cyan source positions, violet infrastructure'}</title>
      {[-360,0,360].map(offset=><g key={offset} transform={`translate(${offset},0)`}>
        {landPaths.map((path,i)=><path
          key={i}
          d={path}
          fill="rgb(var(--color-hover))"
          stroke="rgb(var(--color-line))"
          strokeWidth={0.4}
          vectorEffect="non-scaling-stroke"
          fillRule="evenodd"
        />)}
        {assets.map(asset=>asset.geometry.type==='Point'?<circle
          key={asset.id}
          cx={asset.geometry.coordinates[0]}
          cy={-asset.geometry.coordinates[1]}
          r={view.width*0.004}
          fill="#c4b5fd"
          opacity={0.75}
        >
          <title>{asset.name} · {asset.geometry_method}</title>
        </circle>:<path
          key={asset.id}
          d={geometryPath(asset.geometry)}
          fill="#a78bfa"
          fillOpacity={0.25}
          stroke="#c4b5fd"
          strokeWidth={1}
          vectorEffect="non-scaling-stroke"
        >
          <title>{asset.name} · {asset.geometry_method}</title>
        </path>)}
        {features.map(({row,feature},i)=>{
          const active=!selected || selected===row.record_id
          const title=`${row.warning_identifier} · ${feature.properties.method}`
          const g=feature.geometry
          return g.type==='Point'?<circle
            key={i}
            cx={g.coordinates[0]}
            cy={-g.coordinates[1]}
            r={view.width*(active?0.006:0.004)}
            fill="#4cc9f0"
            opacity={active?1:0.3}
            onClick={()=>{
              onSelect(row.record_id)
              setCustom(null)
            }}
          >
            <title>
              {title}
            </title>
          </circle>:<path
            key={i}
            d={geometryPath(g)}
            fill={g.type==='Polygon' || g.type==='MultiPolygon'?'#f5b942':'none'}
            fillOpacity={active?0.16:0.04}
            stroke="#f5b942"
            strokeOpacity={active?1:0.25}
            strokeWidth={active?1.5:0.75}
            vectorEffect="non-scaling-stroke"
            fillRule="evenodd"
            onClick={()=>{
              onSelect(row.record_id)
              setCustom(null)
            }}
          >
            <title>
              {title}
            </title>
          </path>
        })}
      </g>)}
    </svg>
    <p className="text-xs text-muted">{labels?.caption ?? 'Cyan: source positions · Amber: explicitly described warning polygons, tracks and distance areas · Violet: infrastructure context. Select a warning below to focus the map. Geometry parsing and infrastructure proximity are local calculations; neither confirms an oil disruption.'} <a
      className="text-accent-text underline"
      href="https://www.naturalearthdata.com/about/terms-of-use/"
      target="_blank"
      rel="noreferrer"
    >Made with Natural Earth · public-domain land basemap</a>. Not for navigation.</p>
    <label className="text-xs">{labels?.focus ?? 'Focus warning'} <select
      className="ml-2 max-w-full rounded border border-edge bg-panel p-2"
      value={selected}
      onChange={e=>{
        onSelect(e.target.value)
        setCustom(null)
      }}
    >
      <option value="">{labels?.all ?? "All displayed warnings"}</option>
      {rows.filter(row=>ngaGeometry(row).features.length).map(row=><option
        key={row.record_id}
        value={row.record_id}
      >
        {row.warning_identifier}
      </option>)}
    </select></label>
  </div>
}
