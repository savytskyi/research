import { Link } from 'react-router-dom'
import { PageHeader } from '../components/PageHeader'
import { link, panel } from '../components/ResearchControls'
import { useTheme } from '../hooks/useTheme'
import { densities, themes, type Density, type Theme } from '../lib/themePreference'

export default function AppearancePage() {
  const { theme, selectTheme, density, selectDensity, storageFailed } = useTheme()
  return (
    <>
      <PageHeader eyebrow="Settings" title="Appearance" subtitle="Theme and display density for this browser."
        actions={<Link className={link} to="/charts/gallery?view=ui">UI gallery</Link>} />
      <div className="space-y-stack">
        <fieldset className={panel}>
          <legend className="px-1 text-section font-semibold">Theme</legend>
          <div className="grid gap-stack sm:grid-cols-2 xl:grid-cols-4">
            {(Object.keys(themes) as Theme[]).map((id) => (
              <label key={id} className={`flex cursor-pointer flex-col gap-2 rounded-panel border p-2 hover:bg-hover ${theme === id ? 'border-accent' : 'border-edge'}`}>
                <span data-theme={id} aria-hidden="true" className="flex items-center gap-1 rounded-panel border border-edge bg-ink px-2 py-1.5">
                  <span className="h-4 flex-1 rounded-sm border border-edge bg-panel" />
                  <span className="h-4 flex-1 rounded-sm bg-elevated" />
                  <span className="h-4 flex-1 rounded-sm bg-foreground" />
                  <span className="h-4 flex-1 rounded-sm bg-muted" />
                  <span className="h-4 flex-1 rounded-sm bg-accent" />
                </span>
                <span className="flex items-center gap-2 text-body font-medium">
                  <input type="radio" name="theme" value={id} checked={theme === id} onChange={() => selectTheme(id)} />
                  {themes[id].name}
                </span>
              </label>
            ))}
          </div>
        </fieldset>
        <fieldset className={panel}>
          <legend className="px-1 text-section font-semibold">Density</legend>
          <div className="flex flex-wrap gap-stack">
            {(Object.keys(densities) as Density[]).map(id => (
              <label key={id} className={`flex min-h-control cursor-pointer items-center gap-2 rounded-panel border px-2.5 text-body font-medium hover:bg-hover ${density === id ? 'border-accent' : 'border-edge'}`}>
                <input type="radio" name="density" value={id} checked={density === id} onChange={() => selectDensity(id)} />
                {densities[id]}
              </label>
            ))}
          </div>
        </fieldset>
        {storageFailed && <p role="status" className="text-xs text-amber">Browser storage is unavailable. Your selection lasts until reload.</p>}
      </div>
    </>
  )
}
