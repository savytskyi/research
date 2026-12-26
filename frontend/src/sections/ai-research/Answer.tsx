import { memo, useMemo, useState } from 'react'
import Markdown, { type Components } from 'react-markdown'
import { Link } from 'react-router-dom'
import remarkGfm from 'remark-gfm'
import { link } from '../../components/ResearchControls'
import { ToolSteps } from './ToolResult'
import { answerText, references, type Answer as AnswerData } from './transcript.ts'

const components: Components = {
  a: ({ href = '', children }) => /^\/(?!\/)/.test(href)
    ? <Link className={link} to={href}>{children}</Link>
    : <a className={link} href={href} target="_blank" rel="noreferrer noopener">{children}</a>,
  // Text from a model can contain addresses chosen by somebody else. Loading an image would send them a request.
  img: ({ alt }) => <span className="text-muted">[image: {alt || 'not shown'}]</span>,
  table: ({ children }) => <div className="my-2 overflow-x-auto"><table className="w-full border-collapse text-table tabular-nums">{children}</table></div>,
  th: ({ children, style }) => <th style={style} className="border-b border-line px-2 py-1 text-left font-medium text-muted">{children}</th>,
  td: ({ children, style }) => <td style={style} className="border-b border-edge px-2 py-1 align-top">{children}</td>,
  pre: ({ children }) => <pre className="my-2 overflow-x-auto rounded-panel border border-edge bg-ink p-3 text-table">{children}</pre>,
  code: ({ children }) => <code className="font-mono text-table">{children}</code>,
  h1: ({ children }) => <h3 className="mt-3 text-section font-semibold">{children}</h3>,
  h2: ({ children }) => <h3 className="mt-3 text-section font-semibold">{children}</h3>,
  h3: ({ children }) => <h4 className="mt-3 text-body font-semibold">{children}</h4>,
  ul: ({ children }) => <ul className="my-1.5 list-disc space-y-1 pl-5">{children}</ul>,
  ol: ({ children }) => <ol className="my-1.5 list-decimal space-y-1 pl-5">{children}</ol>,
  p: ({ children }) => <p className="my-1.5 leading-relaxed">{children}</p>,
}

const Text = memo(function Text({ text }: { text: string }) {
  return <div className="max-w-4xl break-words text-sm"><Markdown remarkPlugins={[remarkGfm]} components={components}>{text}</Markdown></div>
})

function notice({ stop, stopped }: AnswerData) {
  if (stopped) return 'Stopped before the answer was complete.'
  if (stop === 'length') return 'The answer reached the output limit and is incomplete.'
  if (stop === 'refusal') return 'The model declined to answer this request.'
  return null
}

function Footer({ answer, retry }: { answer: AnswerData; retry?: () => void }) {
  const [copied, setCopied] = useState(false)
  const { usage } = answer
  const text = answerText(answer)
  const copy = () => void navigator.clipboard.writeText(text).then(() => setCopied(true), () => setCopied(false))
  const action = 'text-accent-text hover:underline'
  return <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-label text-muted">
    {text && typeof navigator !== 'undefined' && 'clipboard' in navigator && <button type="button" className={action} onClick={copy}>{copied ? 'Copied' : 'Copy'}</button>}
    {retry && <button type="button" className={action} onClick={retry}>Retry</button>}
    {answer.model && <span>{answer.model}</span>}
    {usage && <span>{usage.input.toLocaleString('en-US')} in · {usage.output.toLocaleString('en-US')} out
      {usage.cost_usd !== null && !usage.local && ` · about $${usage.cost_usd.toFixed(usage.cost_usd < 0.1 ? 4 : 2)}`}{usage.local && ' · local model'}</span>}
  </div>
}

export function Answer({ answer, running, status, retry }: { answer: AnswerData; running: boolean; status?: string; retry?: () => void }) {
  const used = useMemo(() => running ? null : references(answer.parts), [answer.parts, running])
  const note = notice(answer)
  return <div className="min-w-0 space-y-3" aria-busy={running}>
    {answer.parts.map((part, index) => part.kind === 'text'
      ? <Text key={index} text={part.text} />
      : <ToolSteps key={index} steps={part.steps} running={running} />)}
    {running && <p role="status" className="text-body text-muted">{status}</p>}
    {!running && !answer.parts.length && <p className="text-body text-muted">There is no answer yet.</p>}
    {note && <p className="text-body text-amber">{note}</p>}
    {used && (used.series.length > 0 || used.pages.length > 0) && <details className="text-table text-muted">
      <summary className="cursor-pointer">Data used: {used.series.length ? `${used.series.length} series` : used.pages.length === 1 ? '1 page' : `${used.pages.length} pages`}</summary>
      <ul className="mt-1 space-y-0.5">
        {used.series.map(item => <li key={item.key}>{item.title} · {item.source}{item.latest && ` · through ${item.latest}`} · <code>{item.key}</code></li>)}
        {used.pages.map(path => <li key={path}><Link className={link} to={path}>Open {path}</Link></li>)}
      </ul>
    </details>}
    {!running && <Footer answer={answer} retry={retry} />}
  </div>
}
