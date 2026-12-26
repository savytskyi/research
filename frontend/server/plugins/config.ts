import { setting } from '../infra/env.ts'

export function trustedLocalPlugins(root: string) {
  return setting(root, 'SR_PLUGIN_TRUSTED_LOCAL') === '1'
}
