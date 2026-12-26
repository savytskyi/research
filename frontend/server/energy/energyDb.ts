import { createReadCache } from '../../shared/lib/readCache.ts'
import { checkoutRoot } from '../checkoutRoot.ts'
import { PythonWorker, PythonWorkerError } from '../infra/pythonWorker.ts'
import { storageReadEnvironment } from '../storage/storagePaths.ts'
import { NotPublishedError } from '../infra/notPublished.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
export { publishedFundamentals } from './fundamentalsPublication.ts'

export class EnergyNotFound extends HttpRequestError {
  constructor(message: string) { super(message, 404) }
}

// Code and data roots may differ. The worker always uses the checkout's interpreter.
const TIMEOUT_MS = Number(process.env.SR_ENERGY_SERVE_TIMEOUT_MS || 120_000)
const READ_IDLE = process.env.SR_ENERGY_SERVE_READ_IDLE || '60'

class EnergyWorker extends PythonWorker {
  constructor(root: string, scoresOnly = false) {
    super({
      cwd: checkoutRoot, args: ['-m', 'backend.orchestration.energy_serve', root], timeout: TIMEOUT_MS,
      idle: scoresOnly ? 30_000 : undefined,
      env: { ...storageReadEnvironment(), SR_STORAGE_READ_IDLE: scoresOnly ? '5' : READ_IDLE }
    })
  }

  override async request<T>(op: string, args: Record<string, unknown> = {}, signal?: AbortSignal): Promise<T> {
    try {
      return await super.request<T>(op, args, signal)
    } catch (error) {
      if (error instanceof PythonWorkerError) {
        if (error.kind === 'not_published') throw new NotPublishedError(error.message)
        if (error.kind === 'not_found') throw new EnergyNotFound(error.message)
      }
      throw error
    }
  }
}

const workers = new Map<string, EnergyWorker>()
export function energyDb(root: string) {
  let worker = workers.get(root)
  if (!worker) {
    worker = new EnergyWorker(root)
    workers.set(root, worker)
  }
  return worker
}

type FundamentalsOp = 'oil_fundamentals' | 'gas_fundamentals'
const scoreWorkers = new Map<string, EnergyWorker>()
const pendingScores = createReadCache<unknown>({ ttlMs: 0, maxEntries: 0 })

// Scores combine several stores and run analytics. Keep their queue away from
// catalog generation checks and share identical scores already being computed.
export function fundamentalsScore(root: string, op: FundamentalsOp, signal?: AbortSignal): Promise<unknown> {
  const key = JSON.stringify([root, op])
  let worker = scoreWorkers.get(root)
  if (!worker) {
    worker = new EnergyWorker(root, true)
    scoreWorkers.set(root, worker)
  }
  const scoreWorker = worker
  return pendingScores(key, sharedSignal => scoreWorker.request(op, {}, sharedSignal), signal)
}

export function stopEnergyWorkers() {
  for (const worker of [...workers.values(), ...scoreWorkers.values()]) worker.stop()
  workers.clear()
  scoreWorkers.clear()
  pendingScores.clear()
}
process.once('exit', stopEnergyWorkers)
