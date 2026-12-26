import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ErrorState, LoadingState } from '../../components/LoadingState'
import { button, link, panel } from '../../components/ResearchControls'
import { aiApi, ask, type Conversation, type ProviderStatus, type Status, type StreamEvent, type Transcript } from './api.ts'
import { Answer } from './Answer'
import { ModelPicker, type Choice } from './ModelPicker'
import { exchanges, withStep, withText, type Answer as AnswerData } from './transcript.ts'

const EXAMPLES: [string, string[]][] = [
  ['Energy', ['How do the latest U.S. crude inventories compare with their five-year seasonal average?', 'How does natural gas storage compare with the same week of previous years?']],
  ['Positioning', ['How extreme is speculative positioning in crude oil compared with its history?']],
  ['Options', ['Which instruments have an implied volatility percentile above 80?']],
  ['Cross-asset', ['What is the correlation between Bitcoin, gold and Nasdaq over the last 90 days?']],
  ['Crypto', ['How many days of Bitcoin order book data do I have across exchanges, and how many levels per side?', 'What is the average Bitcoin liquidity within 0.5% of the mid price on each exchange?']],
  ['Market depth', ['How much historical crude oil market depth do I have?']],
  ['Macro', ['Which economic releases are scheduled this week?']],
  ['Data quality', ['Which collectors are failing or stale?', 'Which datasets have missing observations in the last seven days?']],
]
const LAST = 'ai-research:model'
const message = (reason: unknown) => reason instanceof Error ? reason.message : String(reason)

function remembered(): Choice | null {
  try {
    const value = JSON.parse(localStorage.getItem(LAST) ?? 'null') as Choice | null
    return value && typeof value.provider === 'string' && typeof value.model === 'string' ? value : null
  } catch {
    return null
  }
}

function initialChoice(status: Status, usable: ProviderStatus[], conversation?: Conversation): Choice {
  const available = (provider?: string | null) => usable.some(item => item.id === provider)
  if (conversation?.model && available(conversation.provider)) return { provider: conversation.provider!, model: conversation.model }
  const last = remembered()
  if (last && available(last.provider)) return last
  if (available(status.default_provider)) return { provider: status.default_provider!, model: status.default_model ?? '' }
  return { provider: usable[0]?.id ?? '', model: usable[0]?.models[0] ?? '' }
}

function History({ items, current, onRename, onDelete }: {
  items: Conversation[]; current?: string; onRename: (item: Conversation, title: string) => void; onDelete: (item: Conversation) => void
}) {
  const [editing, setEditing] = useState<string>()
  const [confirming, setConfirming] = useState<string>()
  if (!items.length) return <p className="px-2 py-1 text-table text-muted">No conversations yet.</p>
  return <ul className="space-y-0.5">{items.map(item => <li key={item.id} className={`group rounded-panel px-2 py-1 ${item.id === current ? 'bg-elevated' : 'hover:bg-hover'}`}>
    {editing === item.id
      ? <form onSubmit={event => {
        event.preventDefault()
        onRename(item, String(new FormData(event.currentTarget).get('title')))
        setEditing(undefined)
      }}>
        <input name="title" aria-label="Conversation title" autoFocus defaultValue={item.title} maxLength={200} onBlur={() => setEditing(undefined)}
          className="w-full rounded-panel border border-line bg-ink px-1 text-body" />
      </form>
      : <Link to={`/ai/${item.id}`} className="block truncate text-body" title={item.title} aria-current={item.id === current ? 'page' : undefined}>{item.title}</Link>}
    <div className="flex gap-3 text-label text-muted">
      <span className="flex-1">{item.updated_at.slice(0, 16).replace('T', ' ')}</span>
      <button type="button" className="hover:text-foreground" onClick={() => setEditing(item.id)}>Rename</button>
      <button type="button" className={confirming === item.id ? 'text-negative' : 'hover:text-foreground'} onBlur={() => setConfirming(undefined)}
        onClick={() => confirming === item.id ? onDelete(item) : setConfirming(item.id)}>{confirming === item.id ? 'Delete?' : 'Delete'}</button>
    </div>
  </li>)}</ul>
}

function Setup({ enabled }: { enabled: boolean }) {
  return <section className={`${panel} max-w-2xl space-y-2`}>
    <h2 className="text-section font-semibold">{enabled ? 'Connect a model' : 'AI Chat is turned off'}</h2>
    <p className="text-sm text-muted">Chat uses your own API key or a model on your computer. Nothing is sent until you add one and ask a question. The rest of the
      dashboard and the MCP server do not need it.</p>
    <Link className={link} to="/settings/ai">Open AI Research settings</Link>
  </section>
}

type Live = { conversation: string; question: string; answer: AnswerData; status: string }

export default function ResearchPage() {
  const { conversation: id } = useParams()
  const navigate = useNavigate()
  const [status, setStatus] = useState<Status>()
  const [items, setItems] = useState<Conversation[]>([])
  const [transcript, setTranscript] = useState<Transcript>()
  const [chosen, setChosen] = useState<Choice>()
  const [draft, setDraft] = useState('')
  const [live, setLive] = useState<Live>()
  const [error, setError] = useState('')
  const running = useRef<AbortController | null>(null)
  const opened = useRef(id)
  const end = useRef<HTMLDivElement>(null)

  const refresh = useCallback(async () => setItems((await aiApi.conversations()).conversations), [])
  useEffect(() => {
    let active = true
    Promise.all([aiApi.status(), aiApi.conversations()]).then(([found, list]) => {
      if (!active) return
      setStatus(found)
      setItems(list.conversations)
    }, reason => active && setError(message(reason)))
    return () => {
      active = false
      running.current?.abort()
    }
  }, [])
  useEffect(() => {
    opened.current = id
    if (!id) return
    const controller = new AbortController()
    aiApi.conversation(id, controller.signal).then(setTranscript, reason => {
      if (!controller.signal.aborted) setError(message(reason))
    })
    return () => controller.abort()
  }, [id])
  useEffect(() => {
    // Follow the answer unless the reader scrolled away from it.
    const top = end.current?.getBoundingClientRect().top
    if (live && top !== undefined && (!live.answer.parts.length || top < window.innerHeight + 600)) end.current?.scrollIntoView({ block: 'end' })
  }, [live])

  const usable = status?.providers.filter(item => item.configured) ?? []
  const current = transcript?.id === id ? transcript : undefined
  const choice = chosen ?? (status ? initialChoice(status, usable, current) : { provider: '', model: '' })

  function receive(event: StreamEvent) {
    if (event.name === 'error') return setError(event.data.message)
    setLive(state => {
      if (!state) return state
      const { answer } = state
      if (event.name === 'thinking') return { ...state, status: event.data.round === 1 ? 'Thinking…' : 'Reading the results…' }
      if (event.name === 'text') return { ...state, status: 'Writing…', answer: { ...answer, parts: withText(answer.parts, event.data.delta) } }
      if (event.name === 'tool_start' || event.name === 'tool_result') return { ...state, status: 'Reading data…', answer: { ...answer, parts: withStep(answer.parts, event.data) } }
      return state
    })
  }

  async function send(question: string, retry = false) {
    if (running.current || !question.trim() || !choice.provider || !choice.model) return
    const controller = new AbortController()
    running.current = controller
    setError('')
    let key = id
    try {
      if (!key) {
        key = (await aiApi.create()).id
        navigate(`/ai/${key}`)
      }
      setLive({ conversation: key, question, answer: { parts: [] }, status: 'Starting…' })
      if (!retry) setDraft('')
      try {
        localStorage.setItem(LAST, JSON.stringify(choice))
      } catch { /* The choice is only a convenience. */ }
      await ask(key, retry ? { retry, ...choice } : { text: question, ...choice }, controller.signal, receive)
    } catch (reason) {
      if (!controller.signal.aborted) setError(message(reason))
    } finally {
      running.current = null
      if (key) await settle(key)
    }
  }

  /** Show the stored answer. After a stop the server needs a moment to store the partial one. */
  async function settle(key: string) {
    try {
      for (let attempt = 0; attempt < 10; attempt++) {
        const found = await aiApi.conversation(key)
        // The reader may have opened another conversation while this one was answered.
        if (opened.current === key) setTranscript(found)
        if (!found.answering) break
        await new Promise(done => setTimeout(done, 300))
      }
      await refresh()
    } catch (reason) {
      setError(message(reason))
    }
    setLive(undefined)
  }

  async function change(action: Promise<unknown>, deleted?: string) {
    try {
      await action
      await refresh()
      if (deleted && deleted === id) navigate('/ai')
    } catch (reason) {
      setError(message(reason))
    }
  }

  const shown = live && live.conversation === id ? live : undefined
  const past = current ? exchanges(current.messages) : []
  // The live exchange replaces the stored copy of the same question.
  const visible = shown && past.at(-1)?.question === shown.question ? past.slice(0, -1) : past
  const ready = Boolean(status?.chat_enabled && usable.length)
  if (!status) return error ? <ErrorState message={error} /> : <LoadingState label="Starting AI Research…" />
  return <div className="grid min-w-0 gap-4 lg:grid-cols-[15rem_minmax(0,1fr)]">
    <aside className="min-w-0 space-y-2" aria-label="Conversations">
      <div className="flex items-center justify-between gap-2">
        <Link to="/ai" className={`${button} inline-flex items-center`} onClick={() => setError('')}>New conversation</Link>
        <Link to="/settings/ai" className={`${link} text-table`}>Settings</Link>
      </div>
      <div className="max-h-48 overflow-y-auto lg:max-h-[70vh]">
        <History items={items} current={id} onRename={(item, title) => void change(aiApi.rename(item.id, title))}
          onDelete={item => void change(aiApi.remove(item.id), item.id)} />
      </div>
    </aside>
    <section className="flex min-w-0 flex-col gap-5" aria-label="Conversation">
      <h1 className="text-page font-semibold">{current?.title ?? 'AI Research'}</h1>
      {!ready && <Setup enabled={status.chat_enabled} />}
      {id && !current && !error && !shown && <LoadingState compact />}
      {!id && !shown && ready && <div className="space-y-3">
        <p className="max-w-2xl text-sm text-muted">Ask about the data on this installation. Answers use read-only tools, and every step can be opened and checked.</p>
        <div className="grid gap-3 md:grid-cols-2">{EXAMPLES.map(([domain, questions]) => <div key={domain} className={panel}>
          <h2 className="text-label font-medium uppercase tracking-wide text-muted">{domain}</h2>
          <ul>{questions.map(question => <li key={question}>
            <button type="button" className="py-1 text-left text-body hover:text-accent-text" onClick={() => setDraft(question)}>{question}</button>
          </li>)}</ul>
        </div>)}</div>
      </div>}
      {visible.map((item, index) => <article key={index} className="space-y-3">
        <p className="max-w-3xl whitespace-pre-wrap break-words rounded-panel bg-elevated px-3 py-2 text-sm">{item.question}</p>
        <Answer answer={item.answer} running={false} retry={ready && !live && index === visible.length - 1 ? () => void send(item.question, true) : undefined} />
      </article>)}
      {shown && <article className="space-y-3">
        <p className="max-w-3xl whitespace-pre-wrap break-words rounded-panel bg-elevated px-3 py-2 text-sm">{shown.question}</p>
        <Answer answer={shown.answer} running status={shown.status} />
      </article>}
      {error && <ErrorState message={error} hint={null} />}
      {ready && <form className="space-y-2 border-t border-edge py-3" onSubmit={event => {
        event.preventDefault()
        void send(draft)
      }}>
        <textarea aria-label="Question" rows={2} maxLength={20_000} value={draft} placeholder="Ask about your data"
          className="w-full resize-y rounded-panel border border-line bg-elevated px-3 py-2 text-sm" onChange={event => setDraft(event.target.value)}
          onKeyDown={event => {
            if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return
            event.preventDefault()
            void send(draft)
          }} />
        <div className="flex flex-wrap items-center justify-between gap-2">
          <ModelPicker providers={usable} choice={choice} onChange={setChosen} disabled={Boolean(live)} />
          {live
            ? <button type="button" className={button} onClick={() => running.current?.abort()}>Stop</button>
            : <button className={button} disabled={!draft.trim() || !choice.model}>Ask</button>}
        </div>
        {!usable.find(item => item.id === choice.provider)?.local && <p className="text-label text-muted">Questions and permitted data are sent to the
          selected provider. Data whose terms do not allow it is withheld from the model.</p>}
      </form>}
      {/* The margin keeps the form above the pinned synchronization bar. */}
      <div ref={end} className="scroll-mb-20" />
    </section>
  </div>
}
