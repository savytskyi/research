import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createHash } from 'node:crypto'
import { gzipSync } from 'node:zlib'
import Papa from 'papaparse'
import { currentClaims, decodeInference, latestRevisions } from '../server/trade/physicalContract.ts'
import { dailyPoints, dataAge, freshness, physicalNumber, safeSourceUrl, tankerGroups, tankerObservations, observationAgeReference, hasNumericSeries, inferenceStaleReasons } from '../src/lib/physical.ts'
import { loadPhysical } from '../server/trade/physical.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

test('satellite observations and prepared comparisons remain separate from official claims', async () => {
  const root = await mkdtemp(join(tmpdir(), 'satellite-evidence-test-'))
  const dir = join(root, 'data/clean/firms/versions/test')
  try {
    await mkdir(dir, { recursive: true })
    const tables = {
      display_observations: [
        { record_id: 'heat', revision_id: 'heat-new', observed_at: '2026-10-01T00:42:00Z', source: 'firms', frp_mw: '12.0' }
      ],
      display_coverage: [{ source: 'firms', date: '2026-10-01', coverage_kind: 'successful_query_not_overpass_coverage' }],
      display_indicators: [{ source: 'firms', status: 'insufficient_query_history', difference: '', current_days: '1' }]
    }
    const files: Record<string, {path: string; sha256: string}> = {}
    for (const [name, rows] of Object.entries(tables)) {
      const text = Papa.unparse(rows)
      const path = `data/clean/firms/versions/test/${name}.csv`
      await writeFile(join(root, path), text)
      files[name] = { path, sha256: createHash('sha256').update(text).digest('hex') }
    }
    await writeFile(join(root, 'data/clean/firms/current.json'), JSON.stringify({files}))
    await mkdir(join(root, 'data/derived'), { recursive: true })
    await writeFile(join(root, 'data/derived/satellite_evidence_regions.json'), JSON.stringify({
      rois: [{id: 'empty-area', name: 'Area without detections', roi_sha256: 'geometry', geometry_method: 'Verified buffer'}],
      coverage_gaps: ['Pipeline routes remain unverified.']
    }))
    const response = await loadPhysical(root)
    assert.equal(response.satelliteRegions!.rois[0].id, 'empty-area')
    assert.equal(response.satelliteRegions!.coverage_gaps[0], 'Pipeline routes remain unverified.')
    assert.deepEqual(response.satelliteEvidence!.firms.rows.map(r => r.revision_id), ['heat-new'])
    assert.equal(response.satelliteIndicators![0].difference, '')
    assert.equal(response.sources.aramco.rows.length, 0)
    assert.equal(response.inference, null)
    await writeFile(join(dir, 'corrupt-coverage.csv'), 'tampered')
    files.display_coverage.path = 'data/clean/firms/versions/test/corrupt-coverage.csv'
    await writeFile(join(root, 'data/clean/firms/current.json'), JSON.stringify({files}))
    const bad = await loadPhysical(root)
    assert.equal(bad.satelliteEvidence!.firms.rows.length, 0)
    assert.match(bad.satelliteEvidence!.firms.error!, /integrity/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('missing numbers remain null; measured zeros remain zero', () => {
  for (const value of ['', ' ', undefined, null, 'bad']) assert.equal(physicalNumber(value), null)
  assert.equal(physicalNumber('0'), 0)
})
test('fresh retrieval does not reset observation age or stale warning', () => {
  const now = Date.parse('2026-10-04T00:00:00Z')
  assert.equal(dataAge('2026-09-01', now), 33)
  assert.equal(freshness('2026-09-01', 14, now), 'stale')
  assert.equal(freshness('2026-09-25', 14, now), 'observed')
  assert.equal(freshness('', 14, now), 'unavailable')
  assert.equal(freshness('invalid', 14, now), 'unavailable')
})
test('calendar gaps interrupt charts and GFW geography versions are separate', () => {
  const points = dailyPoints([{ date: '2026-09-01', value: '1' }, { date: '2026-09-03', value: '0' }], { calls: 'value' })
  assert.deepEqual(points.map(p => p.calls), [1, null, 0])
  const groups = tankerGroups([
    { zone_sha256: 'a', observation_date: '2026-09-01', metric: 'tanker_arrivals', value: '2' },
    { zone_sha256: 'a', observation_date: '2026-09-03', metric: 'tanker_departures', value: '1' },
    { zone_sha256: 'b', observation_date: '2026-09-01', metric: 'tanker_arrivals', value: '7' }
  ])
  assert.equal(groups.length, 2)
  assert.equal(groups[0].points[0].departures, null)
  assert.equal(groups[0].points[1].arrivals, null)
  assert.equal(groups[1].points[0].arrivals, 7)
})
test('provenance accepts only HTTP(S) links', () => {
  assert.equal(safeSourceUrl('javascript:alert(1)'), null)
  assert.equal(safeSourceUrl('https://example.com/a'), 'https://example.com/a')
})
test('missing collectors and credentials are explicit, independent states', async () => {
  const root = await mkdtemp(join(tmpdir(), 'physical-test-'))
  try {
    await mkdir(join(root, 'state'))
    await writeFile(join(root, 'state/gfw_health.json'), JSON.stringify({ poll_status: 'skipped', detail: 'GFW_API_TOKEN absent; no observation refresh' }))
    const data = await loadPhysical(root)
    assert.equal(data.inference, null)
    assert.equal(data.sources.gfw.rows.length, 0)
    assert.match(data.sources.gfw.health.detail, /TOKEN absent/)
    assert.equal(data.sources.copernicus.error, 'Processed dataset unavailable')
    assert.deepEqual(data.features, [])
  } finally { await rm(root, { recursive: true, force: true }) }
})
test('read only the manifest generation, reject corrupt files and recover on refresh', async () => {
  const root = await mkdtemp(join(tmpdir(), 'physical-test-'))
  const dir = join(root, 'data/clean/copernicus')
  const content = 'revision_id,roi_id,observation_date,source\nyanbu,yanbu_crude_terminal,2026-09-20,copernicus\nother,juaymah,2026-09-30,copernicus\n'
  try {
    await mkdir(dir, { recursive: true })
    await writeFile(join(dir, 'rows.csv'), content)
    const manifest = (sha256: string) => JSON.stringify({ files: { satellite_observations: { path: 'data/clean/copernicus/rows.csv', sha256 } } })
    await writeFile(join(dir, 'current.json'), manifest('bad'))
    let data = await loadPhysical(root)
    assert.match(data.sources.copernicus.error!, /integrity/)
    assert.equal(data.sources.copernicus.rows.length, 0)
    await writeFile(join(dir, 'current.json'), manifest(createHash('sha256').update(content).digest('hex')))
    data = await loadPhysical(root)
    assert.equal(data.sources.copernicus.error, null)
    assert.equal(data.sources.copernicus.rows.length, 1)
    assert.equal(data.sources.copernicus.rows[0].revision_id, 'yanbu')
    assert.equal(data.sources.gfw.error, 'Processed dataset unavailable')
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('a matching digest cannot make malformed CSV a successful partial source', async () => {
  const root = await mkdtemp(join(tmpdir(), 'physical-test-'))
  const dir = join(root, 'data/clean/copernicus')
  const content = 'revision_id,roi_id\nvalid,yanbu_crude_terminal\nbroken,yanbu_crude_terminal,extra\n'
  try {
    await mkdir(dir, {recursive: true})
    await writeFile(join(dir, 'rows.csv'), content)
    await writeFile(join(dir, 'current.json'), JSON.stringify({files: {satellite_observations: {
      path: 'data/clean/copernicus/rows.csv', sha256: createHash('sha256').update(content).digest('hex')
    }}}))
    const data = await loadPhysical(root)
    assert.equal(data.sources.copernicus.error, 'Invalid processed CSV')
    assert.deepEqual(data.sources.copernicus.rows, [])
  } finally { await rm(root, {recursive: true, force: true}) }
})

test('PortWatch charts select only compatible tanker calls and the exact port comparison', async () => {
  const root = await mkdtemp(join(tmpdir(), 'physical-test-'))
  const dir = join(root, 'data/clean/portwatch')
  const tables = {
    port_activity_revisions: 'revision_id,port_id,source_field,unit,vessel_category,observation_date,value\nport:old,port570,portcalls_tanker,calls,tanker,2026-09-25,2\n',
    port_activity_daily: 'port_id,source_field,unit,vessel_category,observation_date,value\nport570,portcalls_tanker,calls,tanker,2026-09-25,0\nport1091,portcalls_tanker,calls,tanker,2026-09-25,3\nport570,portcalls,calls,total,2026-09-25,999\nport570,imports_tanker,tonnes,tanker,2026-09-25,999\n',
    port_activity_features_daily: 'port_id,source_field,unit,vessel_category,date,average_7d\nport570,portcalls_tanker,calls,tanker,2026-09-25,2\nport1091,portcalls_tanker,calls,tanker,2026-09-25,8\n',
    saudi_port_comparisons_daily: 'comparison,source_field,unit,date,left_value,right_value\nyanbu_king_fahd_vs_ras_tanura,portcalls_tanker,calls,2026-09-25,0,3\nmonitored_saudi_red_sea_vs_gulf,portcalls_tanker,calls,2026-09-25,5,9\n'
  }
  try {
    await mkdir(dir, { recursive: true })
    await mkdir(join(root, 'data/derived'), { recursive: true })
    await writeFile(join(root, 'data/derived/infrastructure_status_daily.csv'), Papa.unparse([inferenceRow()]))
    const files: Record<string, {path:string; sha256:string}> = {}
    for (const [name, content] of Object.entries(tables)) {
      const compressed = gzipSync(content)
      await writeFile(join(dir, `${name}.csv.gz`), compressed)
      files[name] = { path: `data/clean/portwatch/${name}.csv.gz`, sha256: createHash('sha256').update(compressed).digest('hex') }
    }
    await writeFile(join(dir, 'current.json'), JSON.stringify({files}))
    const data = await loadPhysical(root)
    assert.equal(data.sources.portwatch.error, null)
    assert.equal(data.sources.portwatch.rows.length, 1)
    assert.equal(data.sources.portwatch.rows[0].value, '0')
    assert.equal(data.comparisonObservations[0].port_id, 'port1091')
    assert.equal(data.features.length, 1)
    assert.equal(data.comparisons.length, 1)
    assert.equal(data.comparisons[0].right_value, '3')
    assert.equal(data.evidenceRecords['port:old'].value, '2')
  } finally { await rm(root, {recursive:true, force:true}) }
})


test('current claims follow article revisions, including removal of every relevant claim', () => {
  const claims = [
    { record_id: 'a-claim', revision_id: 'c1', publication_revision_id: 'a1' },
    { record_id: 'a-claim', revision_id: 'c2', publication_revision_id: 'a2' },
    { record_id: 'b-claim', revision_id: 'c3', publication_revision_id: 'b1' }
  ]
  const articles = [
    { record_id: 'a', revision_id: 'a1', retrieved_at: '2026-09-01' },
    { record_id: 'a', revision_id: 'a2', retrieved_at: '2026-09-02' },
    { record_id: 'b', revision_id: 'b1', retrieved_at: '2026-09-01' },
    { record_id: 'b', revision_id: 'b2', retrieved_at: '2026-09-03' }
  ]
  assert.deepEqual(currentClaims(claims, articles).map(row => row.revision_id), ['c2'])
  assert.equal(latestRevisions([...articles].reverse()).find(row => row.record_id === 'a')?.revision_id, 'a2')
})

test('day precision matches backend calendar freshness; future dates are not fresh', () => {
  const now = Date.parse('2026-10-04T18:00:00Z')
  assert.equal(freshness('2026-09-20', 14, now), 'observed')
  assert.equal(freshness('2026-09-20T10:00:00Z', 14, now), 'stale')
  assert.equal(dataAge('2026-10-05', now), null)
  assert.equal(freshness('2026-10-05', 14, now), 'unavailable')
  assert.equal(observationAgeReference({ time_precision: 'day', observation_date: '2026-09-20', age_reference_at: '2026-09-20T00:00:00Z' }), '2026-09-20')
})

test('recent SAR or non-tanker records cannot make tanker evidence fresh', () => {
  const rows = [
    { product: 'port_visits', vessel_type: 'tanker', observation_date: '2026-08-01' },
    { product: 'sar_matched', vessel_type: 'tanker', observation_date: '2026-10-03' },
    { product: 'ais_presence', vessel_type: 'cargo', observation_date: '2026-10-03' }
  ]
  assert.equal(tankerObservations(rows).length, 1)
  assert.equal(freshness(tankerObservations(rows)[0].observation_date, 14, Date.parse('2026-10-04')), 'stale')
})

test('empty numeric charts are unavailable and invalid dates cannot crash chart construction', () => {
  assert.equal(hasNumericSeries([{date:'2026-09-25',value:null}], ['value']), false)
  assert.equal(hasNumericSeries([{date:'2026-09-25',value:0}], ['value']), true)
  assert.deepEqual(dailyPoints([{date:'2026-99-01',value:'1'},{date:'2026-02-31',value:'2'}], {value:'value'}), [])
})

function inferenceRow() {
  return {
    asset: 'East-West Pipeline',
    asset_id: 'sa_east_west_pipeline',
    as_of_at: '2026-10-01T00:00:00Z',
    rule_version: 'physical-disruption-v2',
    official_status: 'unknown',
    official_status_date: '',
    inferred_status: 'likely_operating',
    confidence: 'medium',
    confidence_reason: 'Two proxies',
    latest_observation_at: '2026-10-01',
    latest_available_at: '2026-10-01',
    rule_parameters: JSON.stringify({freshness_days:14,official_freshness_days:30}),
    official_signal: '{}',
    port_signal: JSON.stringify({latest_date:'2026-09-19',evidence:['port:old']}),
    tanker_signal: '{}',
    satellite_signal: '{}',
    supporting_evidence: '["port:old"]',
    conflicting_evidence: '[]',
    evidence_revision_ids_json: '["port:old"]',
    rules_triggered: '["two_normal_proxies"]',
    disagreement: 'False'
  }
}

test('invalid inference JSON shapes are rejected before reaching React', () => {
  const row = inferenceRow()
  assert.equal(decodeInference(row).inferred_status, 'likely_operating')
  assert.throws(() => decodeInference({...row,supporting_evidence:'null'}), /Invalid inference array/)
  assert.throws(() => decodeInference({...row,rule_parameters:'null'}), /Invalid inference object/)
  assert.throws(() => decodeInference({...row,port_signal:'{"evidence":"bad"}'}), /Invalid inference evidence/)
  assert.throws(() => decodeInference({...row,rule_parameters:'{"freshness_days":-1}'}), /threshold/)
})

test('new satellite input cannot mask an aged physical decision input', () => {
  const result = decodeInference(inferenceRow())
  assert.deepEqual(inferenceStaleReasons(result, Date.parse('2026-10-04')), ['PortWatch decision input is stale'])
})

test('a fresh latest observation cannot mask an aged decision window', () => {
  const result = decodeInference({...inferenceRow(), port_signal: JSON.stringify({
    latest_date: '2026-09-25', evidence: ['port:old'], minimum_comparable_days: 5,
    current_dates: ['2026-09-19','2026-09-20','2026-09-21','2026-09-22','2026-09-23','2026-09-24','2026-09-25']
  })})
  assert.deepEqual(inferenceStaleReasons(result, Date.parse('2026-10-05')), [])
  assert.deepEqual(inferenceStaleReasons(result, Date.parse('2026-10-06')),
    ['PortWatch decision window no longer has enough fresh days'])
})

test('individually fresh windows still need enough shared fresh days', () => {
  const signal = (dates: string[], ref: string) => JSON.stringify({
    latest_date: '2026-09-25', evidence: [ref], minimum_comparable_days: 5,
    current_dates: dates.map(day => `2026-09-${day}`)
  })
  const result = decodeInference({...inferenceRow(),
    port_signal: signal(['19','20','21','22','23','25'], 'port:old'),
    tanker_signal: signal(['19','20','21','22','24','25'], 'gfw:old'),
    supporting_evidence: '["port:old","gfw:old"]'
  })
  assert.deepEqual(inferenceStaleReasons(result, Date.parse('2026-10-03')), [])
  assert.deepEqual(inferenceStaleReasons(result, Date.parse('2026-10-04')),
    ['Physical decision windows no longer share enough fresh days'])
})

test('malformed inference leaves source data usable; outside-ROI scene revisions are excluded', async () => {
  const root = await mkdtemp(join(tmpdir(), 'physical-test-'))
  const dir = join(root, 'data/clean/copernicus')
  const content = Papa.unparse([
    {
      record_id:'scene',
      revision_id:'old',
      roi_id:'yanbu_crude_terminal',
      observation_date:'2026-09-25',
      retrieved_at:'2026-09-26',
      processing_status:'metadata_recorded'
    },
    {record_id:'scene',revision_id:'new',roi_id:'yanbu_crude_terminal',observation_date:'2026-09-25',retrieved_at:'2026-09-27',processing_status:'outside_roi'},
    {
      record_id:'other',
      revision_id:'inside',
      roi_id:'yanbu_anchorage',
      observation_date:'2026-09-20',
      retrieved_at:'2026-09-21',
      processing_status:'metadata_recorded'
    }
  ])
  try {
    await mkdir(dir, {recursive:true})
    await mkdir(join(root,'data/derived'), {recursive:true})
    await writeFile(join(root,'data/derived/infrastructure_status_daily.csv'), Papa.unparse([{...inferenceRow(),supporting_evidence:'null'}]))
    await writeFile(join(dir,'rows.csv'),content)
    await writeFile(
      join(
        dir,
        'current.json'
      ),
      JSON.stringify({files:{satellite_observations:{
            path:'data/clean/copernicus/rows.csv',
            sha256:createHash('sha256').update(content).digest('hex')
          }}})
    )
    const data = await loadPhysical(root)
    assert.equal(data.inference, null)
    assert.match(data.inferenceError!, /Invalid inference array/)
    assert.deepEqual(data.sources.copernicus.rows.map(row => row.revision_id), ['inside'])
  } finally { await rm(root, {recursive:true, force:true}) }
})

test('notice revisions, source restrictions and published dates reach the shared physical endpoint', async () => {
  const root = await mkdtemp(join(tmpdir(), 'physical-notice-test-'))
  try {
    const dir = join(root, 'data/clean/iraq_somo')
    await mkdir(dir, { recursive: true })
    await mkdir(join(root, 'state'), { recursive: true })
    const articles = JSON.stringify([
      { record_id: 'doc', revision_id: 'v1', retrieved_at: '2026-09-01T00:00:00Z' },
      { record_id: 'doc', revision_id: 'v2', retrieved_at: '2026-10-01T00:00:00Z' }
    ])
    const claims = 'record_id,revision_id,publication_revision_id,source,publication_date,claim_text,claimed_status,source_class\na,a1,v1,iraq_somo,2026-09-01,The refinery is shut down.,shut,official_statement\nb,b1,v2,iraq_somo,2026-09-01,The refinery is operating normally.,operating,official_statement\n'
    const files: Record<string, { path: string; sha256: string }> = {}
    for (const [name, body, ext] of [['articles', articles, 'json'], ['claims', claims, 'csv']]) {
      await writeFile(join(dir, `${name}.${ext}`), body)
      files[name] = { path: `data/clean/iraq_somo/${name}.${ext}`, sha256: createHash('sha256').update(body).digest('hex') }
    }
    await writeFile(join(dir, 'current.json'), JSON.stringify({ files }))
    await writeFile(join(root, 'state/ukmto_health.json'), JSON.stringify({ poll_status: 'permission_required', detail: 'HTTP 403; no events refreshed' }))
    const data = await loadPhysical(root)
    assert.equal(data.noticeSources?.iraq_somo.rows.length, 1)
    assert.equal(data.noticeSources?.iraq_somo.rows[0].revision_id, 'b1')
    assert.equal(data.noticeHistory?.[0].revision_id, 'a1')
    assert.equal(data.noticeSources?.ukmto.health.poll_status, 'permission_required')
    assert.equal(data.noticeSources?.ukmto.rows.length, 0)
    assert.equal(freshness(data.noticeSources?.iraq_somo.rows[0].publication_date, 30, Date.parse('2026-10-11')), 'stale')
    assert.equal(data.inference, null)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('notice conflicts retain both statements, respect publication precision and separate force majeure', async () => {
  const { noticeConflicts } = await import('../server/trade/physicalContract.ts')
  const statement = (revision_id: string, claimed_status: string, publication_date: string, published_at = '') => ({
    source_class: 'official_statement', asset_id: 'named_terminal', claim_type: 'status_statement', revision_id, claimed_status, publication_date, published_at
  })
  const shut = statement('shut', 'shut', '2026-10-11')
  const operating = statement('open', 'operating', '2026-10-11')
  assert.deepEqual(noticeConflicts([shut, operating])[0].revisionIds, ['shut', 'open'])
  assert.equal(noticeConflicts([shut, { ...operating, publication_date: '2026-10-12' }]).length, 0)
  assert.equal(noticeConflicts([shut, { ...operating, asset_id: '' }]).length, 0)
  assert.equal(noticeConflicts([shut, { ...operating, source_class: 'independent_observation' }]).length, 0)
  assert.equal(noticeConflicts([{ ...shut, publication_date: '2026-02-31' }, { ...operating, publication_date: '2026-02-31' }]).length, 0)
  assert.equal(noticeConflicts([shut, { ...operating, claim_type: 'shutdown_mention' }]).length, 0)
  assert.equal(noticeConflicts([shut, { ...operating, publication_date: '', published_at: '' }]).length, 0)
  assert.equal(noticeConflicts([statement('s', 'shut', '', '2026-10-11T01:00:00Z'), statement('o', 'operating', '', '2026-10-11T02:00:00Z')]).length, 0)
  assert.equal(noticeConflicts([shut, { ...operating, claim_type: 'force_majeure_statement', claimed_status: 'force_majeure_declared' }]).length, 0)
  assert.equal(
    noticeConflicts([
      {
        ...shut,
        claim_type: 'force_majeure_statement',
        claimed_status: 'force_majeure_declared'
      },
      {
        ...operating,
        claim_type: 'force_majeure_statement',
        claimed_status: 'force_majeure_lifted'
      }
    ]).length,
    1
  )
})
