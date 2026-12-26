import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createHash } from 'node:crypto'
import Papa from 'papaparse'
import { ngaRegions, ngaPoints, ngaStatus } from '../src/lib/nga.ts'
import { loadPhysical, selectNgaHistory } from '../server/trade/physical.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

test('NGA explicit expiry does not overwrite source status or renew with retrieval', () => {
  const row = {
    effective_status: 'active',
    valid_until: '2026-10-12T10:00:00Z',
    warning_expires_at: '2026-10-12T10:00:00Z',
    source_status: 'INFORCE',
    retrieved_at: '2026-10-12T12:00:00Z'
  }
  assert.equal(ngaStatus(row, Date.parse('2026-10-12T11:00:00Z')), 'expired_by_explicit_time')
  assert.equal(row.source_status, 'INFORCE')
  assert.equal(ngaStatus({...row,effective_status:'cancelled'}, Date.parse('2026-10-12T11:00:00Z')), 'cancelled')
})
test('NGA map validates positions and region metadata', () => {
  assert.deepEqual(ngaPoints({geographic_coordinates_json:'[[56,26],[200,26],null,[],[56,"26"]]'}), [[56,26]])
  assert.deepEqual(
    ngaRegions({region_matches_json:'[{"id":"hormuz","name":"Hormuz","basis":["explicit_place_name"],"oil_context":["Oil transit"]},null]'}).map(r=>r.id),
    ['hormuz']
  )
  assert.deepEqual(ngaRegions({region_matches_json:'<html>404</html>'}), [])
})
test('NGA is separate from infrastructure inference; CSV checksums gate both tables', async () => {
  const root = await mkdtemp(join(tmpdir(),'nga-test-'))
  try {
    const dir=join(root,'data/clean/nga/versions/test')
    await mkdir(dir,{recursive:true})
    const warning={
      record_id:'nga:HYDROPAC:1/2026',
      revision_id:'new',
      original_text:'GULF OF OMAN. NAVIGATION WARNING.',
      effective_status:'active',
      market_impact:'not_established'
    }
    const tables={warnings:[warning],revisions:[{...warning,revision_id:'old'},warning]}
    const files: Record<string,{path:string;sha256:string}>={}
    for (const [name,rows] of Object.entries(tables)) {
      const text=Papa.unparse(rows)
      const path=`data/clean/nga/versions/test/${name}.csv`
      await writeFile(join(root,path),text)
      files[name]={path,sha256:createHash('sha256').update(text).digest('hex')}
    }
    await writeFile(join(root,'data/clean/nga/current.json'),JSON.stringify({files}))
    const data=await loadPhysical(root)
    assert.equal(data.ngaWarnings!.rows.length,1)
    assert.equal(data.ngaHistory!.length,2)
    assert.equal(data.inference,null)
    assert.equal(data.sources.aramco.rows.length,0)
    files.revisions.path='data/clean/nga/versions/test/corrupt.csv'
    await writeFile(join(root,files.revisions.path),'tampered')
    await writeFile(join(root,'data/clean/nga/current.json'),JSON.stringify({files}))
    const bad=await loadPhysical(root)
    assert.equal(bad.ngaWarnings!.rows.length,0)
    assert.match(bad.ngaWarnings!.error!,/integrity/)
  } finally { await rm(root,{recursive:true,force:true}) }
})

test('operation windows and inferred calendar years cannot expire an in-force warning', () => {
  const row={effective_status:'active',valid_until:'2026-10-01T23:59:59Z',validity_basis:'interval_unknown;source_day_range;publication_year_assumption'}
  assert.equal(ngaStatus(row,Date.parse('2026-10-12')), 'active')
  assert.equal(ngaStatus({...row,warning_expires_at:''},Date.parse('2026-10-12')), 'active')
  assert.equal(ngaStatus({...row,validity_basis:'explicit_self_cancellation_time'},Date.parse('2026-10-12')), 'expired_by_explicit_time')
})

test('dashboard omits unrelated global history and retains exact cancellation evidence', () => {
  const warnings=[{record_id:'relevant',revision_id:'new',cancellation_revision_id:'cancel-unmatched'}]
  const ledger=[
    {record_id:'relevant',revision_id:'old',region_matches_json:'[]'},
    {record_id:'relevant',revision_id:'new',region_matches_json:'[]'},
    {record_id:'formerly-relevant',revision_id:'former',region_matches_json:'[{"id":"hormuz"}]'},
    {record_id:'cancel',revision_id:'cancel-unmatched',region_matches_json:'[]'},
    {record_id:'unrelated',revision_id:'other',region_matches_json:'[]'}
  ]
  assert.deepEqual(selectNgaHistory(warnings,ledger).map(r=>r.revision_id),['old','new','former','cancel-unmatched'])
  assert.equal(ledger.length,5)
})

test('source geometry paths validate types and preserve polygons without joining points', async () => {
  const {featureCollection,geometryPath,allPositions,ngaWindows,ngaProximity}=await import('../src/lib/ngaGeo.ts')
  const polygon={type:'Polygon' as const,coordinates:[[[0,0],[1,0],[1,1],[0,0]] as [number,number][]]}
  assert.match(geometryPath(polygon),/ Z$/)
  assert.equal(allPositions(polygon).length,4)
  const collection=featureCollection({features:[
      {
        geometry:polygon,
        properties:{}
      },
      {
        geometry:{
          type:'Point',
          coordinates:[
            0,
            Infinity
          ]
        },
        properties:{}
      },
      {
        geometry:{
          type:'LineString',
          coordinates:[]
        },
        properties:{}
      }
    ]})
  assert.equal(collection.features.length,1)
  assert.deepEqual(ngaWindows({validity_windows_json:'broken'}),[])
  assert.deepEqual(ngaProximity({infrastructure_matches_json:'[{"id":"p","name":"Port","distance_nm":null,"references":[]}]'}),[])
})

test('rich geometry CSV uses the declared comma delimiter instead of guessing semicolons', async()=>{
  const root=await mkdtemp(join(tmpdir(),'nga-rich-csv-'))
  try{
    const geometry = JSON.stringify({ type: 'Point', coordinates: [56, 24] }).replaceAll('"', '""')
    const data = Buffer.from(
      'record_id,original_text,geometry_json\n'
      + `nga:synthetic:1,"Exercise only; second clause; third clause\nsecond line","${geometry}"\n`,
    )
    await mkdir(join(root,'data/clean/nga/versions/test'),{recursive:true})
    const files:Record<string,{path:string;sha256:string}>={}
    for(const name of ['warnings','revisions']){
      const path=`data/clean/nga/versions/test/${name}.csv`
      await writeFile(join(root,path),data)
      files[name]={path,sha256:createHash('sha256').update(data).digest('hex')}
    }
    await writeFile(join(root,'data/clean/nga/current.json'),JSON.stringify({files}))
    const response=await loadPhysical(root)
    assert.equal(response.ngaWarnings!.error,null)
    assert.equal(response.ngaWarnings!.rows.length,1)
    assert.equal(response.ngaWarnings!.rows[0].record_id,'nga:synthetic:1')
  }finally{await rm(root,{recursive:true,force:true})}
})
