import { publishedFundamentals } from '../energy/fundamentalsPublication.ts'
import type { HttpRequestError } from '../infra/httpRequest.ts'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { storageReadEnvironment } from '../storage/storagePaths.ts'

type Dashboard = 'inventory-intel' | 'supply-demand' | 'market-structure'
const VERSION: Record<Dashboard, number> = { 'inventory-intel': 3, 'supply-demand': 5, 'market-structure': 4 }
type View = 'overview' | 'signals'
type Publication = Partial<Record<View, unknown>> & { window?: number, deadline: number }

const runDashboard = pythonCli('Dashboard publication', {
  maxBuffer: 32 * 1024 * 1024,
  timeout: 120_000,
  env: storageReadEnvironment,
})
const pending = new Map<string, Promise<unknown>>()

function current(bytes: Buffer | null): Publication | null {
  if (!bytes) return null
  try {
    const bundle = JSON.parse(bytes.toString()) as Publication
    if (Date.now() < bundle.deadline * 1000) return bundle
  } catch (error) {
    if (!(error instanceof SyntaxError) && !(error instanceof TypeError)) throw error
  }
  return null
}

export async function loadPublishedDashboard(
  root: string, dashboard: Dashboard, view: View, ErrorType: typeof HttpRequestError,
  window?: number, run: PythonRunner = runDashboard, signal?: AbortSignal,
): Promise<unknown> {
  const bundle = current(await publishedFundamentals(root, dashboard, VERSION[dashboard]))
  signal?.throwIfAborted()
  if (bundle?.[view] != null && (window === undefined || bundle.window === window)) {
    return bundle[view]
  }

  const key = JSON.stringify([root, dashboard, view, window])
  const active = pending.get(key)
  if (active) return active
  const args = ['-m', 'backend.analytics.assessment.dashboard_publish', dashboard, view]
  if (window !== undefined) args.push(String(window))
  // A fallback can publish the shared dashboard bundle. Once started it owns that publication.
  const job = run(args, root)
    .then(stdout => parsePythonResponse(stdout, ErrorType, 'Dashboard publication returned invalid JSON'))
    .finally(() => pending.delete(key))
  pending.set(key, job)
  console.info(JSON.stringify({ kind: 'dashboard.fallback', dashboard, view }))
  return job
}
