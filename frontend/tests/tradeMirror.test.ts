import assert from 'node:assert/strict'
import test from 'node:test'
import { createHash } from 'node:crypto'
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadTradeMirror } from '../server/trade/tradeMirror.ts'
import type { TradeMirrorExporter, TradeMirrorIndex } from '../shared/types/tradeMirror.ts'

const shard = (exporter: string) => JSON.stringify({
  schema_version: 1,
  method_version: 1,
  exporter,
  exporter_name: exporter,
  notes: [],
  records: [],
  observations: [],
  coverage: [],
  subtotals: [{
    period: '2026-01',
    unit: 'tonnes',
    value: 10,
    kind: 'observed_destination_subtotal',
    is_national_total: false,
    lower_bound: true,
    comparable_to_previous_month: false,
    partner_bases: ['origin'],
    product_scopes: ['crude incl. condensate'],
    label: 'Sum of 1 observed importing market(s) in tonnes; not national exports',
    markets: [{
      market: 'JP',
      source: 'Japan Customs',
      reporting_country: 'JP',
      value: 10,
      partner_basis_class: 'origin',
      product_scope: 'crude incl. condensate',
      partial_market: false
    }]
  }],
  overlaps: [],
  markets: [],
  direct: {
    jodi_first_numeric: null,
    jodi_last_numeric: null,
    jodi_last_row: null,
    jodi_suspect_zero_months: [],
    partner_report_sources: [],
    partner_report_months: []
  },
  comparisons: [],
})

async function fixture(content = shard('RU'), file = `exporters/RU-${'a'.repeat(20)}.json`, exporter = 'RU') {
  const root = await mkdtemp(join(tmpdir(), 'trade-mirror-'))
  const base = join(root, 'data/derived/trade_mirror')
  await mkdir(join(base, 'exporters'), { recursive: true })
  await writeFile(join(base, file), content)
  const sha256 = createHash('sha256').update(content).digest('hex')
  const index = {
    schema_version: 1,
    method_version: 1,
    published_at: '2026-10-30T00:00:00+00:00',
    notes: [],
    priority_exporters: [exporter],
    source_precedence: [],
    aggregate_markets: {},
    inputs: [],
    unmapped_partners: [],
    validation: { status: 'passed', exporters_checked: 1, records: 0 },
    exporters: [{
      exporter,
      name: exporter,
      file,
      sha256,
      records: 0,
      mirror: {
        first_period: null,
        last_period: null,
        months_with_observations: 0,
        monitored_markets: [],
        latest: null,
        overlaps: 0,
        markets: []
      },
      direct: {},
      blind_spots: { unobserved_reference_importers: [], exporter_absent_from_publishing_markets: [], lagging_markets: [] }
    }]
  }
  await writeFile(join(base, 'index.json'), JSON.stringify(index))
  return { root, base, file }
}

test('catalog lists exporters and an exporter shard is served after its checksum is verified', async () => {
  const { root } = await fixture()
  const index = await loadTradeMirror(root, null) as TradeMirrorIndex
  assert.deepEqual(index.exporters.map(e => e.exporter), ['RU'])
  const ru = await loadTradeMirror(root, 'RU') as TradeMirrorExporter
  assert.equal(ru.exporter, 'RU')
  assert.equal(ru.subtotals[0].is_national_total, false)
  assert.equal(ru.subtotals[0].lower_bound, true)
})

test('unknown or malformed exporters are not found, never read from disk', async () => {
  const { root } = await fixture()
  await assert.rejects(loadTradeMirror(root, 'IR'), /not found/)
  await assert.rejects(loadTradeMirror(root, '../index'), /not found/)
})

test('a tampered shard, an unsafe path or a mismatched exporter is refused', async () => {
  const tampered = await fixture()
  await writeFile(join(tampered.base, tampered.file), shard('RU') + ' ')
  await assert.rejects(loadTradeMirror(tampered.root, 'RU'), /checksum mismatch/)
  const unsafe = await fixture(shard('RU'), `exporters/RU-${'a'.repeat(19)}.json`)
  await assert.rejects(loadTradeMirror(unsafe.root, 'RU'), /Invalid trade mirror shard path/)
  const mismatched = await fixture(shard('IQ'))
  await assert.rejects(loadTradeMirror(mismatched.root, 'RU'), /does not match/)
})
