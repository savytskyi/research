import { useEffect, useRef, useState } from 'react'
import { ADMIN_PATH, setAdminPrompt } from '../lib/adminAccess'
import { postJson } from '../lib/http'
import { button } from './ResearchControls'

/** Asks for the administrator password when a request needs it (lib/adminAccess.ts). */
export function AdminSignIn() {
  const dialog = useRef<HTMLDialogElement>(null)
  const waiting = useRef<((signedIn: boolean) => void)[]>([])
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    setAdminPrompt(() => new Promise(resolve => {
      waiting.current.push(resolve)
      if (!dialog.current?.open) dialog.current?.showModal()
    }))
    return () => setAdminPrompt(undefined)
  }, [])
  function finish(signedIn: boolean) {
    setPassword('')
    setError('')
    for (const resolve of waiting.current.splice(0)) resolve(signedIn)
    dialog.current?.close()
  }
  async function signIn() {
    setBusy(true)
    setError('')
    try {
      await postJson(ADMIN_PATH, { password })
      finish(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Sign-in failed')
    } finally { setBusy(false) }
  }
  return <dialog ref={dialog} aria-labelledby="admin-sign-in" onClose={() => finish(false)}
    className="m-auto w-full max-w-sm rounded-xl border border-edge bg-panel p-5 text-inherit backdrop:bg-black/50">
    <form className="space-y-3" onSubmit={event => {
      event.preventDefault()
      void signIn()
    }}>
      <h2 id="admin-sign-in" className="font-semibold">Administrator password</h2>
      <p className="text-sm text-muted">This action changes credentials, recovery or installed code.</p>
      <input className="min-h-control w-full rounded-panel border border-edge bg-ink px-2 text-sm" type="password" autoFocus required
        autoComplete="current-password" aria-label="Administrator password" value={password} onChange={event => setPassword(event.target.value)} />
      {error && <p role="alert" className="text-sm text-negative">{error}</p>}
      <div className="flex justify-end gap-2">
        <button type="button" className={button} onClick={() => finish(false)}>Cancel</button>
        <button className={button} disabled={busy || !password}>{busy ? 'Checking…' : 'Continue'}</button>
      </div>
    </form>
  </dialog>
}
