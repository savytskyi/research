import { existsSync, lstatSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { createRequire } from 'node:module'
import { dirname, relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv, type UserConfig } from 'vite'

import { BUILD_REVISION_FILE, checkoutHead, commitId } from './server/infra/buildRevision.ts'

const frontendRoot = dirname(fileURLToPath(import.meta.url))
const port = 5310
const chartsName = '@savytskyi/charts'

function localCharts(mode: string) {
  const configured = process.env.LOCAL_CHARTS_PATH ?? loadEnv(mode, frontendRoot, 'LOCAL_CHARTS_').LOCAL_CHARTS_PATH
  if (!configured) return
  const root = resolve(frontendRoot, configured)
  try {
    const manifest = JSON.parse(readFileSync(resolve(root, 'package.json'), 'utf8')) as {
      name: string
      exports: Record<string, string | { default: string }>
    }
    if (manifest.name !== chartsName) throw new Error(`package.json must name ${chartsName}`)
    const alias = Object.entries(manifest.exports).flatMap(([name, entry]) => {
      const target = typeof entry === 'string' ? entry : entry.default
      if (!target.startsWith('./dist/')) return []
      const source = resolve(root, target.replace(/^\.\/dist\//, 'src/'))
      const candidates = source.endsWith('.js')
        ? [source.replace(/\.js$/, '.ts'), source.replace(/\.js$/, '.tsx'), source] : [source]
      const replacement = candidates.find(existsSync)
      if (!replacement) throw new Error(`Missing source for ${name}`)
      const specifier = name === '.' ? chartsName : `${chartsName}/${name.slice(2)}`
      const find = new RegExp(`^${specifier.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`)
      return [{ find, replacement }]
    })
    if (!alias.length) throw new Error('No source exports found')
    return { root, alias }
  } catch (error) {
    throw new Error(`Invalid LOCAL_CHARTS_PATH (${configured}): ${error instanceof Error ? error.message : String(error)}`, { cause: error })
  }
}

export default defineConfig(async ({ command, mode, isSsrBuild }): Promise<UserConfig> => {
  const demo = mode === 'demo'
  if (demo && (command !== 'build' || isSsrBuild)) throw new Error('Use npm run serve:demo for the static demo')
  if (demo) {
    const source = loadEnv(mode, frontendRoot, 'VITE_').VITE_SOURCE_URL
    if (source) {
      const url = new URL(source)
      if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) {
        throw new Error('Use a public HTTPS source URL without credentials, query or fragment')
      }
    }
  }
  if (!demo && command === 'build' && !isSsrBuild) {
    // Vite copies public/ verbatim. Keep this list to reviewed, data-free static assets.
    const expected = ['maps/nga-land-attribution.json', 'maps/nga-land.json']
    const publicRoot = resolve(frontendRoot, 'public')
    const assets = readdirSync(publicRoot, { recursive: true, withFileTypes: true })
      .filter(entry => !entry.isDirectory())
      .map(entry => relative(publicRoot, resolve(entry.parentPath, entry.name)).split(sep).join('/'))
      .sort()
    if (assets.join('\n') !== expected.join('\n')) {
      throw new Error('Unexpected public assets. Review frontend/public before building.')
    }
    for (const asset of expected) {
      const file = resolve(frontendRoot, 'public', asset)
      if (!lstatSync(file).isFile()) throw new Error(`Public asset must be a regular file: ${asset}`)
    }
  }
  const env = loadEnv(mode, resolve(frontendRoot, '..'), 'SR_WEB_')
  const base = (env.SR_WEB_BASE || '/').replace(/\/?$/, '/')
  if (!/^\/(?:[\w-]+\/)*$/.test(base)) throw new Error('SR_WEB_BASE must be an absolute URL path')
  const host = env.SR_WEB_HOST || '127.0.0.1'
  const allowedHosts = (env.SR_WEB_ALLOWED_HOSTS || '').split(',').map(host => host.trim()).filter(Boolean)

  const buildRevision = command === 'build' && !demo
    ? checkoutHead(resolve(frontendRoot, '..'), 10_000) ?? commitId(process.env.SR_BUILD_REVISION)
    : null
  const charts = command === 'serve' ? localCharts(mode) : undefined
  const api = command === 'serve' ? (await import('./server/localApi')).localApi(frontendRoot, base) : undefined
  return {
    base: demo ? '/' : base,
    define: isSsrBuild ? { __SERVER_BUILD_REVISION__: JSON.stringify(buildRevision) } : undefined,
    publicDir: demo || isSsrBuild ? false : undefined,
    build: isSsrBuild
      ? { rollupOptions: { output: { chunkFileNames: '[name]-[hash].js' } } }
      : {
          license: { fileName: 'licenses/npm.md' },
          ...(demo && { outDir: 'dist-demo', rollupOptions: { input: resolve(frontendRoot, 'demo.html') } })
        },
    resolve: { alias: charts?.alias, dedupe: ['react', 'react-dom'] },
    optimizeDeps: { exclude: [chartsName], include: ['react', 'react-dom', 'react/jsx-runtime', 'react/jsx-dev-runtime'] },
    plugins: [
      react(),
      charts && {
        name: 'watch-local-charts',
        configureServer(server) {
          server.watcher.add(resolve(charts.root, 'src'))
        }
      },
      !demo && command === 'build' && {
        name: 'build-revision',
        generateBundle() {
          this.emitFile({
            type: 'asset',
            fileName: BUILD_REVISION_FILE,
            source: JSON.stringify({ revision: buildRevision }),
          })
        }
      },
      demo && {
        name: 'demo-manifest',
        writeBundle({ dir }, bundle) {
          if (!dir || !bundle['demo.html']) throw new Error('Missing demo entry')
          const files = Object.keys(bundle).sort().map(name => [
            name, createHash('sha256').update(readFileSync(resolve(dir, name))).digest('hex')
          ])
          writeFileSync(resolve(dir, 'demo-manifest.json'), JSON.stringify(Object.fromEntries(files)))
        }
      },
      api,
      {
        name: 'additional-license-notices',
        apply: 'build',
        generateBundle() {
          if (isSsrBuild) return
          // Vite's report omits imported fonts and the injected preload helper.
          const notices: Record<string, string> = {
            'LICENSE': '../LICENSE',
            'THIRD_PARTY_NOTICES.md': '../THIRD_PARTY_NOTICES.md',
            'NotoSans-OFL.txt': 'src/assets/fonts/OFL.txt',
            'Inter-OFL.txt': 'src/assets/fonts/Inter-OFL.txt',
            'IBMPlexMono-OFL.txt': 'src/assets/fonts/IBMPlexMono-OFL.txt',
            'Vite.txt': 'node_modules/vite/LICENSE.md',
          }
          const chartsPackage = createRequire(import.meta.url).resolve(`${chartsName}/package.json`)
          const chartsRoot = dirname(chartsPackage)
          notices['chart-wasm/LICENSE'] = resolve(chartsRoot, 'LICENSE')
          notices['chart-wasm/THIRD_PARTY_NOTICES.md'] = resolve(chartsRoot, 'THIRD_PARTY_NOTICES.md')
          const wasmNotices = resolve(chartsRoot, 'licenses')
          for (const entry of readdirSync(wasmNotices, { recursive: true, withFileTypes: true })) {
            if (!entry.isFile()) continue
            const source = resolve(entry.parentPath, entry.name)
            if (entry.name === 'NotoSans-OFL.txt') continue
            notices[`chart-wasm/${relative(wasmNotices, source).split(sep).join('/')}`] = source
          }
          for (const [filename, source] of Object.entries(notices)) {
            this.emitFile({
              type: 'asset',
              fileName: `licenses/${filename}`,
              source: readFileSync(resolve(frontendRoot, source)),
            })
          }
        },
      },
    ],
    server: {
      port, strictPort: true, host: '127.0.0.1', cors: false,
      ...(charts && {
        fs: { allow: [frontendRoot, resolve(frontendRoot, '..'), charts.root] },
        watch: { usePolling: true, interval: 150, ignored: ['**/dist-demo/**', '**/dist-server/**'] },
      }),
    },
    preview: { port, strictPort: true, host, allowedHosts, cors: false }
  }
})
