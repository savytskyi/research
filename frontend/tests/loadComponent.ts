import type { TestContext } from 'node:test'
import { createServer } from 'vite'

/** Loads a browser module, with its JSX and extensionless imports, for rendering with react-dom/server. */
export async function loadComponent<T>(t: TestContext, path: string): Promise<T> {
  const server = await createServer({
    configFile: false,
    esbuild: { jsx: 'automatic' },
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
    logLevel: 'silent',
  })
  t.after(() => server.close())
  return await server.ssrLoadModule(path) as T
}
