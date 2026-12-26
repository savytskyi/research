import { readFile } from 'node:fs/promises'
import { createHash } from 'node:crypto'
import { resolve, sep } from 'node:path'
import Papa from 'papaparse'
import { readDatasetText } from '../storage/datasets.ts'
import type { PhysicalRow } from '../../shared/types/physical.ts'
import type { NgaCoverage, NgaSecurityResponse } from '../../shared/types/nga.ts'
const cached=new Map<string,{digest:string;rows:PhysicalRow[]}>()
export async function loadNgaSecurity(root: string, region='all', page=0): Promise<NgaSecurityResponse> {
  const empty={incidents:[],reports:[],regions:[],total:0,page:0,pageSize:50,generation:''}
  try {
    const manifest=JSON.parse(await readFile(
      resolve(
        root,
        'data/clean/nga/current.json'
      ),
      'utf8'
    )) as {
      files:Record<string,{
        path:string;
        sha256:string
      }>;
      coverage:NgaCoverage
    }
    async function table(name:string) {
      const entry=manifest.files[name]
      if(!entry)throw new Error('NGA security source has not been synchronized')
      const path=resolve(root,entry.path)
      if(!path.startsWith(resolve(root,'data/clean/nga/versions')+sep))throw new Error('Invalid NGA security path')
      let data=cached.get(path)
      if(!data || data.digest!==entry.sha256) {
        // Stored dataset edition (server/datasets.ts): the manifest records the SHA-256 of its canonical CSV text.
        const content=await readDatasetText(root,path,{cache:false})
        if(createHash('sha256').update(content,'utf8').digest('hex')!==entry.sha256)throw new Error('NGA security integrity check failed')
        const parsed=Papa.parse<PhysicalRow>(content,{header:true,skipEmptyLines:true,delimiter:','})
        if(parsed.errors.length)throw new Error('Invalid NGA security CSV')
        data={digest:entry.sha256,rows:parsed.data}
        if(cached.size>8)cached.clear()
        cached.set(path,data)
      }
      return data.rows
    }
    const [incidents,reports]=await Promise.all([table('security_incidents'),table('security_reports')])
    const filtered=incidents.filter(row=>{
      if(region==='all')return true
      try{
        return JSON.parse(row.region_matches_json).some((r:{id:string})=>r.id===region)
      }catch{
        return false
      }
    }).sort((a,b)=>b.occurred_on.localeCompare(a.occurred_on))
    const safePage=Math.max(0,Math.min(Math.ceil(filtered.length/50)-1 || 0,Number.isFinite(page)?Math.trunc(page):0))
    return {error:null,security:manifest.coverage.security,regions:manifest.coverage.regions,
      incidents:filtered.slice(safePage*50,(safePage+1)*50),total:filtered.length,page:safePage,pageSize:50,
      reports:[...reports].sort((a,b)=>b.published_on.localeCompare(a.published_on)).slice(0,25),generation:manifest.files.security_incidents.sha256}
  } catch(error) {
    return {...empty,error:error instanceof Error && !error.message.includes('ENOENT')?error.message:'NGA security data unavailable'}
  }
}
