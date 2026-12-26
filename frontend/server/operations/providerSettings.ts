import { pythonCli } from '../infra/pythonCli.ts'

const providerCommand = pythonCli('Provider settings', { maxBuffer: 1024 * 1024, timeout: 15_000 })
const command = (root: string, args: string[], signal?: AbortSignal) =>
  providerCommand(['-m', 'backend.orchestration.provider_settings', ...args], root, undefined, signal).then(text => JSON.parse(text))

export const listProviderSettings = (root: string, signal?: AbortSignal) => command(root, ['list'], signal)
export const runProviderCommand = (root: string, ...args: string[]) => command(root, args)
