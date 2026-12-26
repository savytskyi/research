import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

// Both the source entry points and the standalone bundle (dist-server) sit one level below frontend/.
export const checkoutRoot = resolve(fileURLToPath(new URL('../..', import.meta.url)))
