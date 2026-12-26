import { panel } from '../ResearchControls'
import { size } from './api'
import type { InventoryReport } from './types'

const kinds: Record<string, string> = {
  authoritative: 'Cannot be recreated', configuration: 'Settings', secret: 'Credentials', derived: 'Can be recalculated', temporary: 'Temporary',
}

export function InventorySection({ inventory, measured, measure }: { inventory: InventoryReport; measured: boolean; measure: () => void }) {
  const cell = 'px-2 py-2 align-top'
  return <section className={panel} aria-labelledby="inventory">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 id="inventory" className="text-section font-semibold">What is stored</h2>
      {!measured && <button type="button" className="text-sm text-accent-text underline" onClick={measure}>Measure sizes (can take minutes)</button>}
    </div>
    <div className="mt-3 overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="text-xs text-muted"><tr>{['Component', 'Used by', 'Type', 'Backup', 'Size', 'If it is lost'].map(label =>
          <th key={label} scope="col" className="px-2 py-1">{label}</th>)}</tr></thead>
        <tbody>
          <tr className="border-t border-edge">
            <th scope="row" className={`${cell} font-medium`}>Databases ({inventory.databases.filter(db => db.exists).length})</th>
            <td className={cell}>All components</td><td className={cell}>{kinds.authoritative}</td><td className={cell}>Full backup</td>
            <td className={`${cell} whitespace-nowrap`}>{size(inventory.databases.reduce((sum, db) => sum + (db.bytes ?? 0), 0))}</td>
            <td className={cell}>Collected history and publication-time evidence.</td>
          </tr>
          {inventory.plugins.map(plugin => <tr key={plugin.id} className="border-t border-edge">
            <th scope="row" className={`${cell} font-medium`}>{plugin.name} {plugin.version}</th>
            <td className={cell}>Plugin{plugin.enabled ? '' : ' (off)'}</td><td className={cell}>{kinds.authoritative}</td>
            <td className={cell}>{plugin.package_retained ? 'Full backup, with the plugin itself' : 'Data only: the plugin package is missing'}</td>
            <td className={`${cell} whitespace-nowrap`}>{size(plugin.bytes)}</td><td className={cell}>{plugin.recovery}
              {plugin.previous_generations > 0 && <span className="block text-xs text-muted">{plugin.previous_generations} older data copies are not backed up.</span>}</td>
          </tr>)}
          {inventory.components.map(row => <tr key={row.id} className="border-t border-edge">
            <th scope="row" className={`${cell} font-medium`}>{row.name}</th>
            <td className={cell}>{row.owner}</td><td className={cell}>{kinds[row.kind]}</td><td className={cell}>{row.backup}</td>
            <td className={`${cell} whitespace-nowrap`}>{row.bytes == null ? '—' : size(row.bytes)}</td><td className={cell}>{row.loss}</td>
          </tr>)}
        </tbody>
      </table>
    </div>
  </section>
}
