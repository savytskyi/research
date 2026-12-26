import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { relative } from '../lib/dataSources'
import { summaryText, type ChangeSummary } from '../lib/changeSummary'

const WIDTH = 300
const CLOSE_DELAY_MS = 150

/**
 * Small dot marking new or revised data on a chart, section or tab (lib/changeIndicators.ts). With `summary`, hovering
 * or clicking it shows what changed since the last view (lib/changeSummary.ts); the summary is built only when opened.
 * Clicking never follows the tab link or toggles the freshness line the dot sits in.
 */
export function ChangeDot({ title = 'New or revised data', className = '', summary }: { title?: string; className?: string; summary?: () => ChangeSummary }) {
  const anchor = useRef<HTMLSpanElement>(null)
  const closeTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const [open, setOpen] = useState<null | 'hover' | 'pinned'>(null)
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null)

  const cancelClose = () => {
    if (closeTimer.current) {
      clearTimeout(closeTimer.current)
      closeTimer.current = null
    }
  }
  const show = (mode: 'hover' | 'pinned') => {
    cancelClose()
    const rect = anchor.current?.getBoundingClientRect()
    if (rect) setPosition({ top: rect.bottom + 6, left: Math.max(8, Math.min(rect.left - 12, window.innerWidth - WIDTH - 8)) })
    setOpen((current) => current === 'pinned' && mode === 'hover' ? current : mode)
  }
  const hide = () => {
    cancelClose()
    closeTimer.current = setTimeout(() => setOpen((current) => current === 'hover' ? null : current), CLOSE_DELAY_MS)
  }

  useEffect(() => {
    if (!open) return
    const close = (event: Event) => {
      if (event.type === 'keydown' && (event as KeyboardEvent).key !== 'Escape') return
      if (event.type === 'pointerdown' && (anchor.current?.contains(event.target as Node) || (event.target as Element | null)?.closest?.('[data-change-summary]'))) return
      setOpen(null)
    }
    window.addEventListener('pointerdown', close, true)
    window.addEventListener('keydown', close)
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    return () => {
      window.removeEventListener('pointerdown', close, true)
      window.removeEventListener('keydown', close)
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
    }
  }, [open])
  useEffect(() => cancelClose, [])

  if (!summary) return <span
    role="img"
    aria-label={title}
    title={title}
    className={`inline-block h-1.5 w-1.5 shrink-0 rounded-full bg-unread align-middle ${className}`}
  />

  const details = open ? summary() : null
  const toggle = (event: React.SyntheticEvent) => {
    event.preventDefault()
    event.stopPropagation()
    if (open === 'pinned') setOpen(null)
    else show('pinned')
  }
  return (
    <>
      <span
        ref={anchor}
        role="button"
        tabIndex={0}
        aria-label={`${title}. Show what changed`}
        aria-expanded={Boolean(open)}
        className={`-m-1 inline-flex cursor-pointer items-center justify-center p-1 align-middle outline-none focus-visible:ring-1 focus-visible:ring-accent ${className}`}
        onMouseEnter={() => show('hover')}
        onMouseLeave={hide}
        onFocus={() => show('hover')}
        onBlur={hide}
        onClick={toggle}
        onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') toggle(event) }}
      >
        <span aria-hidden className="inline-block h-1.5 w-1.5 shrink-0 rounded-full bg-unread" />
      </span>
      {details && position && typeof document !== 'undefined' ? createPortal(
        <div
          data-change-summary
          role="tooltip"
          style={{ top: position.top, left: position.left, width: WIDTH }}
          className="fixed z-50 rounded-panel border border-edge bg-elevated px-3 py-2 text-left text-[11px] font-normal normal-case leading-snug tracking-normal text-subtle shadow-md shadow-black/30"
          onMouseEnter={cancelClose}
          onMouseLeave={hide}
          onClick={(event) => event.stopPropagation()}
        >
          <div className="mb-1 flex items-baseline justify-between gap-2 text-[10px] uppercase tracking-wider text-muted">
            <span>Since your last view</span>
            {details.at ? <span className="normal-case tracking-normal">{relative(details.at)}</span> : null}
          </div>
          {details.sources.length ? (
            <ul className="space-y-1.5">
              {details.sources.map((item) => (
                <li key={item.source} title={item.datasets.length ? `Datasets: ${item.datasets.join(', ')}` : undefined}>
                  <div className="truncate font-semibold text-foreground">{item.name}</div>
                  {item.lines.map((line) => <div key={line} className="flex gap-1.5"><span aria-hidden className="text-accent-text">·</span><span>{line}</span></div>)}
                </li>
              ))}
            </ul>
          ) : <div>{summaryText(details)}</div>}
          {details.more ? <div className="mt-1.5 text-muted">+{details.more} more source{details.more === 1 ? '' : 's'}</div> : null}
        </div>,
        document.body
      ) : null}
    </>
  )
}
