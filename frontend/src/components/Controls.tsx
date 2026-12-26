import type { RangeKey } from '../../shared/lib/stats'

export const ranges: RangeKey[] = ['3M', '6M', '1Y', '3Y', '5Y', '10Y', 'All']

export function SegmentedControl<T extends string>({
  value,
  options,
  onChange,
  label
}: {
  value: T
  options: Array<{ value: T; label: string; disabled?: boolean; title?: string }>
  onChange: (value: T) => void
  label: string
}) {
  return (
    <div className="flex max-w-full gap-1 overflow-x-auto rounded-panel border border-edge bg-ink/60 p-1" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={value === option.value}
          disabled={option.disabled}
          title={option.title}
          onClick={() => onChange(option.value)}
          className={`whitespace-nowrap research-segment rounded-panel px-2.5 text-xs font-medium transition ${value === option.value ? 'bg-accent/15 text-accent-text' : option.disabled ? 'cursor-not-allowed text-muted' : 'text-muted hover:bg-hover hover:text-foreground'}`}
        >
          {option.label}
        </button>
      ))}
    </div>
  )
}

export function RangeControl({ value, onChange }: { value: RangeKey; onChange: (range: RangeKey) => void }) {
  return <SegmentedControl value={value} options={ranges.map((range) => ({ value: range, label: range }))} onChange={onChange} label="Chart time range" />
}

type SegmentValue = string | number
type Segment<T> = { value: T; label: string; title?: string; disabled?: boolean }

const activeAccent = 'bg-accent/15 text-accent-text'
const compactStyles = {
  compact: ['inline-flex rounded-panel border border-edge bg-ink/40 p-0.5', 'research-segment rounded-panel px-2 text-label font-medium transition disabled:cursor-not-allowed disabled:opacity-40', activeAccent],
  roomy: ['inline-flex rounded-panel border border-edge bg-ink/40 p-0.5', 'research-segment rounded-panel px-2.5 text-label font-medium transition', activeAccent],
  outline: ['inline-flex rounded-panel border border-edge p-0.5', 'research-segment rounded-panel px-2 text-label font-medium disabled:opacity-40', activeAccent],
  'roomy-outline': ['inline-flex rounded-panel border border-edge p-0.5', 'research-segment rounded-panel px-2.5 text-label font-medium', activeAccent],
  flush: ['inline-flex overflow-hidden rounded border border-edge text-[11px]', 'research-segment px-2', `${activeAccent} font-semibold`],
  'roomy-flush': ['inline-flex overflow-hidden rounded border border-edge', 'research-segment px-2 text-label font-medium', activeAccent],
  radio: ['flex rounded-panel border border-edge p-0.5 text-[11px]', 'research-segment rounded-panel px-2 disabled:opacity-30', 'bg-edge text-foreground'],
} as const

export function CompactSegmented<T extends SegmentValue>({
  label, options, value, onChange, wrap, variant = 'compact'
}: {
  label: string
  options: readonly (T | Segment<T> | [T, string])[]
  value: T
  wrap?: boolean
  onChange: (value: T) => void
  variant?: keyof typeof compactStyles
}) {
  const [group, button, active] = compactStyles[variant]
  const radio = variant === 'radio'
  const items = options.map(option => {
    if (Array.isArray(option)) return { value: option[0], label: option[1] }
    return typeof option === 'object' ? option : { value: option, label: String(option) }
  })
  return (
    <div role={radio ? 'radiogroup' : 'group'} aria-label={label} className={`${group}${wrap ? ' flex-wrap' : ''}`}>
      {items.map((option: Segment<T>) => {
        const selected = value === option.value
        return <button
          key={option.value}
          type="button"
          role={radio ? 'radio' : undefined}
          aria-checked={radio ? selected : undefined}
          aria-pressed={radio ? undefined : selected}
          title={option.title}
          disabled={option.disabled}
          onClick={() => onChange(option.value)}
          className={`${button} ${selected ? active : 'text-muted hover:bg-hover hover:text-foreground'}`}
        >
          {option.label}
        </button>
      })}
    </div>
  )
}
