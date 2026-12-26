import type { ReactNode } from 'react'

export function AsOfDate({ value, onChange, title, children }: {
  value: string | null
  onChange: (value: string | null) => void
  title: string
  children?: ReactNode
}) {
  return <label className="text-[11px] text-muted" title={title}>As of{' '}
    <input
      type="date"
      value={value ?? ''}
      max={new Date().toISOString().slice(0, 10)}
      onChange={event => onChange(event.target.value || null)}
      className="rounded border border-edge bg-ink px-1.5 py-1 text-xs text-foreground"
    />
    {children}
  </label>
}
