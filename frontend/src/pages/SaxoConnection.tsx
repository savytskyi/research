import { useEffect, useState, type FormEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { adminPost } from '../lib/adminAccess'
import { fetchJson } from '../lib/http'

type Connection = { connected: boolean; hasKey: boolean; realm: 'sim' | 'live' }
const authPath = '/api/saxo/auth'

export function SaxoConnection({ enabled }: { enabled: boolean }) {
  const [params, setParams] = useSearchParams()
  const [notice, setNotice] = useState(() => {
    switch (params.get('saxo')) {
      case 'connected': return 'Saxo sign-in completed.'
      case 'cancelled': return 'Saxo sign-in was cancelled.'
      case 'timeout': return 'Saxo took too long to respond. Try connecting again.'
      case 'unreachable': return 'The dashboard could not reach Saxo. Try connecting again.'
      case 'rejected': return 'Saxo rejected this sign-in. Start a new sign-in and try again.'
      case 'save-failed': return 'Saxo approved the sign-in, but the dashboard could not save the session.'
      case 'failed': return 'Saxo sign-in could not be completed. Try connecting again.'
      default: return ''
    }
  })
  const [connection, setConnection] = useState<Connection | null>(null)
  const [appKey, setAppKey] = useState('')
  const [editingKey, setEditingKey] = useState(false)
  const [connecting, setConnecting] = useState(false)

  useEffect(() => {
    if (params.has('saxo')) {
      const remaining = new URLSearchParams(params)
      remaining.delete('saxo')
      setParams(remaining, { replace: true })
    }
  }, [params, setParams])

  useEffect(() => {
    const controller = new AbortController()
    void fetchJson<Connection>(authPath, { signal: controller.signal }).then(setConnection, () => {
      if (!controller.signal.aborted) setNotice('Could not load Saxo connection status.')
    })
    return () => controller.abort()
  }, [])

  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setConnecting(true)
    setNotice('')
    try {
      const { url } = await adminPost<{ url: string }>(`${authPath}/start`, { appKey: appKey.trim() })
      window.location.assign(url)
    } catch (reason) {
      setNotice(reason instanceof Error ? reason.message : 'Could not start Saxo sign-in.')
      setConnecting(false)
    }
  }

  return (
    <form className="space-y-2 pt-2" onSubmit={connect}>
      <p className="text-xs text-muted" role="status">
        {connection && `Saxo ${connection.realm.toUpperCase()} · ${connection.connected ? 'Connected' : 'Disconnected'}`}
        {notice && <span className="block">{notice}</span>}
      </p>
      {(!connection?.hasKey || editingKey) && (
        <label className="block text-xs">
          Saxo API key
          <input type="password" autoComplete="off" maxLength={256} required value={appKey}
            onChange={event => setAppKey(event.target.value)} disabled={!enabled || connecting}
            className="mt-1 block w-full max-w-sm rounded-md border border-edge bg-ink px-3 py-2 text-sm" />
        </label>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <button type="submit" disabled={!enabled || connecting}
          className="rounded-md border border-edge px-3 py-1.5 text-sm text-accent-text disabled:opacity-50">
          {connecting ? 'Opening Saxo…' : connection?.connected ? 'Reconnect Saxo' : 'Connect Saxo'}
        </button>
        {connection?.hasKey && !editingKey && (
          <button type="button" disabled={!enabled || connecting} onClick={() => setEditingKey(true)}
            className="text-xs text-accent-text underline">Use a different API key</button>
        )}
      </div>
    </form>
  )
}
