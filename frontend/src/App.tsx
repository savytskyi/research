import { Suspense, useLayoutEffect, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { api } from './lib/api'
import { useApi } from './hooks/useApi'
import { AdminSignIn } from './components/AdminSignIn'
import { Layout } from './components/Layout'
import { PageErrorBoundary } from './components/PageErrorBoundary'
import { LoadingState } from './components/LoadingState'
import { RouteRedirect } from './components/RouteRedirect'
import { ThemeContext } from './hooks/useTheme'
import { applyDensity, applyTheme, savedDensity, savedTheme, saveDensity, saveTheme, themeOverride, type Density, type Theme } from './lib/themePreference'
import { AppRoutes } from './routes'
import { DepthPreferences } from './sections/market-depth/DepthPreferences'
import { Plugins, usePlugins } from './plugins/context'

/** Redirect a bookmarked URL to its subject page (config/navigation.ts, sections/). */
function SubjectRedirect({ children }: { children: React.ReactNode }) {
  const location = useLocation()
  // Old bookmarks may carry a menu preference. Keep it out of the embedded route.
  const search = new URLSearchParams(location.search)
  search.delete('nav')
  search.delete('theme')
  const query = search.toString()
  const { navigation } = usePlugins()
  const to = navigation.redirectOf(location.pathname, query ? `?${query}` : '', location.hash)
  return to ? <RouteRedirect to={to} /> : children
}

export default function App() {
  return <Plugins><ResearchApp /></Plugins>
}

function ResearchApp() {
  const { pathname, search, hash, key } = useLocation()
  const navigate = useNavigate()
  const [preference, setPreference] = useState(savedTheme)
  const [density, setDensity] = useState(savedDensity)
  const [themeStorageFailed, setThemeStorageFailed] = useState(false)
  const [densityStorageFailed, setDensityStorageFailed] = useState(false)
  const [dismissedOverride, setDismissedOverride] = useState<string>()
  const override = dismissedOverride === key ? undefined : themeOverride(search)
  const theme = override ?? preference
  useLayoutEffect(() => applyTheme(theme), [theme])

  useLayoutEffect(() => applyDensity(density), [density])

  function selectDensity(next: Density) {
    setDensity(next)
    setDensityStorageFailed(!saveDensity(next))
  }

  function selectTheme(next: Theme) {
    setPreference(next)
    setThemeStorageFailed(!saveTheme(next))
    if (override) {
      setDismissedOverride(key)
      const params = new URLSearchParams(search)
      params.delete('theme')
      void navigate({ pathname, search: params.toString(), hash }, { replace: true })
    }
  }

  const { navigation } = usePlugins()
  const location = navigation.locate(pathname)
  // Only Commodities (Oil) and the Data Explorer tool read the legacy Oil catalog; new sections opt out by default.
  const needsCatalog = Boolean(location.section?.needsOilCatalog)
    || (location.tool !== null && location.tool.id !== 'administration')
  const catalog = useApi(signal => needsCatalog ? api.catalog(signal) : Promise.resolve(null), [needsCatalog])
  return (
    <ThemeContext value={{ theme, selectTheme, density, selectDensity, storageFailed: themeStorageFailed || densityStorageFailed }}>
      <Layout catalog={catalog.data}>
        <PageErrorBoundary path={pathname}>
          <Suspense fallback={<LoadingState />}>
            <SubjectRedirect>
              <DepthPreferences><AppRoutes catalog={catalog.data} /></DepthPreferences>
            </SubjectRedirect>
          </Suspense>
        </PageErrorBoundary>
        <AdminSignIn />
      </Layout>
    </ThemeContext>
  )
}
