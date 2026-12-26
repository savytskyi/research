import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtemp,mkdir,writeFile,rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createHash } from 'node:crypto'
import Papa from 'papaparse'
import {loadNgaSecurity} from '../server/trade/ngaSecurity.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

test('historical security API paginates, filters regions and validates immutable tables',async()=>{
  const root=await mkdtemp(join(tmpdir(),'nga-security-'))
  try {
    await mkdir(join(root,'data/clean/nga/versions/test'),{recursive:true})
    const incidents=Array.from(
      {length:125},
      (_,i)=>({
        record_id:String(i),
        occurred_on:'2024-06-01',
        region_matches_json:JSON.stringify([{id:i<60?'hormuz':'red_sea'}])
      })
    )
    const tables={security_incidents:incidents,security_reports:[{record_id:'report',published_on:'2024-11-27',source:'ONI'}]}
    const files:Record<string,{path:string;sha256:string}>={}
    for(const [name,rows] of Object.entries(tables)){
      const data=Papa.unparse(rows),path=`data/clean/nga/versions/test/${name}.csv`
      await writeFile(join(root,path),data)
      files[name]={path,sha256:createHash('sha256').update(data).digest('hex')}
    }
    const manifest={files,coverage:{regions:[{id:'hormuz',name:'Hormuz'}],security:{status:'ok',asam_status:'discontinued',asam_cutoff:'2024-06-30'}}}
    await writeFile(join(root,'data/clean/nga/current.json'),JSON.stringify(manifest))
    const data=await loadNgaSecurity(root,'hormuz',1)
    assert.equal(data.error,null)
    assert.equal(data.total,60)
    assert.equal(data.incidents.length,10)
    assert.equal(data.security!.asam_status,'discontinued')
    const invalid=await loadNgaSecurity(root,'all',-1)
    assert.equal(invalid.page,0)
    files.security_incidents.path='data/clean/nga/versions/test/bad.csv'
    await writeFile(join(root,files.security_incidents.path),'tampered')
    await writeFile(join(root,'data/clean/nga/current.json'),JSON.stringify(manifest))
    const bad=await loadNgaSecurity(root)
    assert.match(bad.error!,/integrity/)
    assert.equal(bad.incidents.length,0)
  }finally{await rm(root,{recursive:true,force:true})}
})
