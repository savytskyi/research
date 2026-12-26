import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './App'
import { syncPreferences } from './lib/browserPreferences'
import { migratePreferences } from './lib/migratePreferences'
import { applyDensity, applyTheme, savedDensity, savedTheme, themeOverride } from './lib/themePreference'
import './index.css'

try {
  migratePreferences(window.localStorage)
} catch {
  // Browser storage can be disabled or full. Existing preferences remain available for the next attempt.
}

function applyAppearance() {
  applyTheme(themeOverride(window.location.search) ?? savedTheme())
  applyDensity(savedDensity())
}

applyAppearance()
try {
  await syncPreferences()
  applyAppearance()
} catch {
  // Offline or an older server: this browser's own preferences apply.
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <BrowserRouter basename={import.meta.env.BASE_URL}>
      <App />
    </BrowserRouter>
  </StrictMode>
)
