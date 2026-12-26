import { HttpRequestError, isCrossOrigin, isJsonRequest } from '../infra/httpRequest.ts'
import type { AdminAccess } from '../infra/admin.ts'
import type { Route } from '../routes/types.ts'
import { AiService } from './service.ts'

const PREFIX = '/api/ai/'
export const MCP_PATH = '/mcp'

/** Reads and conversations are open like the rest of this private dashboard. Everything that changes what leaves the
 * installation, or shows who used it, needs the administrator password. */
const open = [
  /^(?:status|tools|settings)$/,
  /^providers\/[a-z]+\/models$/,
  /^conversations(?:\/[a-f0-9]{32}(?:\/messages)?)?$/,
]
const administered = /^(?:settings|providers\/[a-z]+\/test|tokens(?:\/[a-f0-9]{12})?|audit)$/

export function aiRoutes(root: string, access: Pick<AdminAccess, 'require'>, service = new AiService(root)) {
  const chat: Route = {
    prefix: PREFIX, methods: ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'],
    async handle({ req, res, suffix, method, signal }) {
      const isOpen = open.some(pattern => pattern.test(suffix)) && !(suffix === 'settings' && method !== 'GET')
      if (!isOpen) {
        if (!administered.test(suffix)) throw new HttpRequestError('Resource not found', 404)
        access.require(req, { recent: suffix === 'tokens' && method === 'POST' })
      }
      if (['POST', 'PUT', 'PATCH'].includes(method) && !isJsonRequest(req.headers['content-type'])) {
        throw new HttpRequestError('A JSON request is required', 415)
      }
      await service.forward(req, res, `/${suffix}`, signal)
    },
  }
  const mcp: Route = {
    path: MCP_PATH, methods: 'ANY',
    async handle({ req, res, signal }) {
      // Browsers send an Origin. A page of another site must not reach the server through a private browser.
      if (isCrossOrigin(req.headers)) throw new HttpRequestError('Cross-origin requests are forbidden', 403)
      const { authorization } = req.headers
      await service.forward(req, res, '/mcp/', signal, authorization ? { authorization } : {})
    },
  }
  return { routes: [chat, mcp], stop: () => service.stop() }
}
