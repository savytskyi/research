import { BlocksTable } from './BlocksTable'
import { Chip } from '../../components/Chip'
import { Panel } from '../../components/ResearchPanel'
import { formatKbd, formatMbd, formatShare } from '../../lib/supplyDemand'
import type { Agreement, Groups, Momr, SpareCapacity, SupplyDemandOverview } from '../../../shared/types/supplyDemand'

import { signed, Stat } from './presentation'

// OPEC+ --------------------------------------------------------------------------------------------------------------------
export function OpecPanel({ opec }: { opec: SupplyDemandOverview['opec'] }) {
  return (
    <Panel className="scroll-mt-4" sources={['opec', 'steo']} title="OPEC+ intelligence" id="opec">
      <div className="grid gap-4 p-4 xl:grid-cols-2">
        <div className="space-y-3">
          <GroupsBlock g={opec.groups} />
          <SpareBlock s={opec.spare_capacity} />
        </div>
        <div className="space-y-3">
          <MomrBlock m={opec.momr} />
          <ExportsBlock opec={opec} />
        </div>
      </div>
    </Panel>
  )
}

function GroupsBlock({ g }: { g: Groups }) {
  return (
    <div>
      <BlocksTable rows={g.rows} caption={`Producer groups · EIA STEO total liquids · ${g.period}`} />
      <p className="mt-1 text-[10px] leading-4 text-muted">Membership as published in the release: {g.classification_note.join(' ')} Country attribution within OPEC+ is checked against the published group totals ({Object.entries(g.classification_supported).map(([k, v]) => `${k}: ${v ? 'reconciles' : 'does not reconcile'}`).join(', ')}).</p>
    </div>
  )
}

function SpareBlock({ s }: { s: SpareCapacity }) {
  if (!s.available) return <p className="text-xs text-muted">Spare capacity: {s.reason}</p>
  return (
    <div className="rounded-lg border border-edge/70 p-3">
      <h3 className="text-[11px] font-bold uppercase tracking-wider text-subtle">OPEC spare crude capacity · EIA estimate</h3>
      <dl className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label={s.period} value={formatKbd(s.value)} /><Stat label="Δ m/m" value={signed(s.mom)} /><Stat label="Δ y/y" value={signed(s.yoy)} />
        <Stat label={`Range since ${s.history_start}`} value={`${formatKbd(s.minimum, false, false)}–${formatKbd(s.maximum)}`} />
      </dl>
      <p className="mt-2 text-[10px] leading-4 text-muted">{s.note} Capacity {formatKbd(s.capacity)}, production {formatKbd(s.crude)}. {s.source}.</p>
    </div>
  )
}

function MomrBlock({ m }: { m: Momr }) {
  if (!m.available) return <p className="text-xs text-muted">OPEC MOMR: {m.reason}</p>
  const doc = m.totals['Total DoC']
  return (
    <div className="space-y-2">
      <h3 className="text-[11px] font-bold uppercase tracking-wider text-subtle">OPEC MOMR {m.vintage} · crude production {m.period}</h3>
      <p className="text-[11px] text-subtle">DoC (OPEC+) {formatKbd(doc?.value)} ({signed(doc?.change)} m/m) · OPEC {formatKbd(m.totals['Total OPEC']?.value)} · non-OPEC DoC {formatKbd(m.totals['Total Non-OPEC DoC']?.value)}</p>
      <div className="max-h-80 overflow-auto">
        <table className="w-full min-w-[520px] text-left text-[11px] [&_td]:whitespace-nowrap">
          <thead className="text-muted">
            <tr>
              {[
                'Country',
                'Secondary',
                'Δ m/m',
                'Share of DoC Δ',
                'Direct comm.',
                'Direct − secondary',
                'Target / deviation'
              ].map(h => <th
                key={h}
                className="px-1.5 py-1 font-semibold"
              >
                {h}
              </th>)}
            </tr>
          </thead>
          <tbody>{m.countries.map(c => (
            <tr key={c.country} className="border-t border-edge/50 text-subtle">
              <td className="px-1.5 py-1 font-semibold text-foreground">
                {c.country}
                {c.opec_member ? '' : <span className="ml-1 text-[10px] text-muted">non-OPEC</span>}
              </td>
              <td className="px-1.5 py-1">{formatKbd(c.value, false, false)}</td>
              <td className="px-1.5 py-1">{signed(c.change)}</td>
              <td className="px-1.5 py-1 text-muted">{formatShare(c.share_of_doc_change)}</td>
              <td className="px-1.5 py-1">
                {c.direct != null ? formatKbd(
                  c.direct,
                  false,
                  false
                ) : <span className="text-muted">
                  {c.direct_status ?? '—'}
                </span>}
              </td>
              <td className="px-1.5 py-1">{signed(c.direct_minus_secondary)}</td>
              <td className="px-1.5 py-1 text-muted">{c.target != null ? `${formatKbd(c.target, false, false)} / ${signed(c.deviation)}` : 'unavailable'}</td>
            </tr>))}</tbody>
        </table>
      </div>
      <p className={`rounded border p-2 text-[11px] leading-4 ${m.quotas.available ? 'border-edge/70 text-subtle' : 'border-amber/30 bg-amber/5 text-amber/90'}`}>
        Quotas and compliance: {m.quotas.available ? `${m.quotas.countries} countries with an applicable net required level.` : m.quotas.reason} {m.quotas.note}
      </p>
      {m.notes.map((n, i) => <p
        key={i}
        className="whitespace-pre-line text-[10px] leading-4 text-muted"
      >
        {n.split('\n').filter(l => l.includes('*')).join('\n')}
      </p>)}
      <p className="text-[10px] text-muted">{m.definition} {m.licensing}</p>
    </div>
  )
}

function ExportsBlock({ opec }: { opec: SupplyDemandOverview['opec'] }) {
  const rows = opec.exports.filter(r => r.available)
  return (
    <details className="text-[11px]">
      <summary className="cursor-pointer font-semibold text-subtle">Production vs observed exports (JODI, {rows.length} countries)</summary>
      <table className="mt-2 w-full text-left">
        <thead className="text-muted">
          <tr>
            {[
              'Country',
              'Month',
              'Production',
              'Exports',
              'Exports / production',
              'Δ production',
              'Δ exports'
            ].map(h => <th
              key={h}
              className="px-1.5 py-1 font-semibold"
            >
              {h}
            </th>)}
          </tr>
        </thead>
        <tbody>{opec.exports.map(r => r.available ? (
          <tr key={r.iso2} className={`border-t border-edge/50 ${r.stale ? 'text-muted' : 'text-subtle'}`}>
            <td className="px-1.5 py-1">{r.country}</td><td className="px-1.5 py-1">{r.period}{r.stale ? ' (stale)' : ''}</td>
            <td className="px-1.5 py-1">{formatKbd(r.production, false, false)}</td><td className="px-1.5 py-1">{formatKbd(r.exports, false, false)}</td>
            <td className="px-1.5 py-1">{r.export_share != null ? `${r.export_share.toFixed(0)}%` : '—'}</td>
            <td className="px-1.5 py-1">{signed(r.production_change)}</td><td className="px-1.5 py-1">{signed(r.exports_change)}</td>
          </tr>) : (
          <tr
            key={r.iso2}
            className="border-t border-edge/50 text-muted"
          >
            <td className="px-1.5 py-1">
              {r.country}
            </td>
            <td
              colSpan={6}
              className="px-1.5 py-1"
            >
              {r.reason}
            </td>
          </tr>))}</tbody>
      </table>
      <p className="mt-1 text-muted">{opec.exports_note}</p>
    </details>
  )
}

// Source agreement ----------------------------------------------------------------------------------------------------------
export function AgreementPanel({ a }: { a: Agreement }) {
  const labels = Object.fromEntries(a.definitions.map(d => [d.id, d.label]))
  return (
    <Panel className="scroll-mt-4" sources={['steo', 'opec', 'eia_international', 'jodi']} title="Source agreement" id="sources">
      <div className="space-y-4 p-4">
        <div className="grid gap-4 xl:grid-cols-2">
          <div>
            <h3 className="text-[11px] font-bold uppercase tracking-wider text-subtle">World supply · STEO vs EIA International <Chip label="same definition" /></h3>
            {a.world_supply.available ? (
              <table className="mt-1 w-full text-left text-[11px]">
                <thead className="text-muted">
                  <tr>
                    {[
                      'Month',
                      'STEO',
                      'EIA Intl',
                      'Difference'
                    ].map(h => <th
                      key={h}
                      className="px-1.5 py-1 font-semibold"
                    >
                      {h}
                    </th>)}
                  </tr>
                </thead>
                <tbody>
                  {a.world_supply.rows.slice(-6).reverse().map(r => <tr
                    key={r.period}
                    className="border-t border-edge/50 text-subtle"
                  >
                    <td className="px-1.5 py-1">
                      {r.period}
                    </td>
                    <td className="px-1.5 py-1">
                      {formatMbd(r.steo)}
                    </td>
                    <td className="px-1.5 py-1">
                      {formatMbd(r.eia_international)}
                    </td>
                    <td className="px-1.5 py-1">
                      {signed(r.difference)}
                    </td>
                  </tr>)}
                </tbody>
              </table>) : <p className="text-xs text-muted">{a.world_supply.reason}</p>}
            <p className="mt-1 text-[10px] leading-4 text-muted">{a.world_supply.explanation}</p>
          </div>
          <div>
            <h3 className="text-[11px] font-bold uppercase tracking-wider text-subtle">World demand · STEO vs OPEC <Chip
              label="different definitions"
              tone="warning"
            /></h3>
            {a.world_demand.available ? (
              <table className="mt-1 w-full text-left text-[11px]">
                <thead className="text-muted">
                  <tr>
                    {[
                      'Period',
                      'STEO avg',
                      'OPEC',
                      'Difference',
                      'STEO basis'
                    ].map(h => <th
                      key={h}
                      className="px-1.5 py-1 font-semibold"
                    >
                      {h}
                    </th>)}
                  </tr>
                </thead>
                <tbody>
                  {a.world_demand.rows.map(r => <tr
                    key={r.period}
                    className="border-t border-edge/50 text-subtle"
                  >
                    <td className="px-1.5 py-1">
                      {r.period}
                    </td>
                    <td className="px-1.5 py-1">
                      {formatMbd(r.steo)}
                    </td>
                    <td className="px-1.5 py-1">
                      {formatMbd(r.opec)}
                    </td>
                    <td className="px-1.5 py-1">
                      {signed(r.difference)}
                    </td>
                    <td className="px-1.5 py-1 text-muted">
                      {r.steo_basis}
                    </td>
                  </tr>)}
                </tbody>
              </table>) : <p className="text-xs text-muted">{a.world_demand.reason}</p>}
            <p className="mt-1 text-[10px] leading-4 text-muted">{a.world_demand.explanation}</p>
          </div>
        </div>
        <div>
          <h3 className="text-[11px] font-bold uppercase tracking-wider text-subtle">Country crude production across sources (latest shared month)</h3>
          <div className="mt-1 overflow-x-auto">
            <table className="w-full min-w-[820px] text-left text-[11px]">
              <thead className="text-muted">
                <tr>
                  {[
                    'Country',
                    'Month',
                    ...a.definitions.map(d => d.label),
                    'Spread'
                  ].map(h => <th
                    key={h}
                    className="px-1.5 py-1 font-semibold"
                  >
                    {h}
                  </th>)}
                </tr>
              </thead>
              <tbody>{a.crude.map(r => (
                <tr key={r.iso2} className="border-t border-edge/50 text-subtle">
                  <td className="px-1.5 py-1 font-semibold text-foreground">{r.country}</td>
                  <td className="px-1.5 py-1">{r.period}</td>
                  {a.definitions.map(d => <td
                    key={d.id}
                    className="px-1.5 py-1"
                    title={r.latest[d.id] ? `Latest: ${formatKbd(r.latest[d.id].value)} in ${r.latest[d.id].period}` : 'not reported'}
                  >
                    {r.values[d.id] != null ? formatKbd(
                      r.values[d.id],
                      false,
                      false
                    ) : r.latest[d.id] ? <span className="text-muted">({r.latest[d.id].period})</span> : <span className="text-muted">—</span>}
                  </td>)}
                  <td className={`px-1.5 py-1 font-semibold ${r.spread_pct != null && r.spread_pct > 10 ? 'text-amber' : 'text-white'}`}>
                    {formatKbd(r.spread)}
                    {r.spread_pct != null ? ` (${r.spread_pct.toFixed(0)}%)` : ''}
                  </td>
                </tr>))}</tbody>
            </table>
          </div>
          <ul className="mt-2 grid gap-1 text-[10px] leading-4 text-muted md:grid-cols-2">
            {a.definitions.map(d => <li key={d.id}><span className="font-semibold text-subtle">{labels[d.id]}:</span> {d.definition}</li>)}
          </ul>
          <p className="mt-1 text-[10px] text-muted">Values are compared only within the same month; a bracketed month marks a source whose latest value is from a
            different month. Spreads above 10% are highlighted. Differences reflect definitions (condensate), methods
            and vintages; no source is treated as correct.</p>
        </div>
        <div>
          <h3 className="text-[11px] font-bold uppercase tracking-wider text-subtle">Deliberately not compared or combined</h3>
          <ul className="mt-1 space-y-1 text-[11px] leading-4 text-muted">
            {a.not_compared.map(n => <li key={n.label}>• <span className="font-semibold text-subtle">{n.label}:</span> {n.reason}</li>)}
          </ul>
        </div>
      </div>
    </Panel>
  )
}
