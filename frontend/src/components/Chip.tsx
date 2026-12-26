import { TONE_CHIP, type Tone } from '../lib/marketPulse'

const toneClasses = {
  ...TONE_CHIP,
  outline: 'border-edge text-subtle',
  'outline-warning': 'border-amber/50 text-amber',
  proxy: 'border-violet-400/50 text-violet-300',
} satisfies Record<Tone | 'outline' | 'outline-warning' | 'proxy', string>

export function Chip({ label, tone = 'neutral', title, allowShrink = false }: {
  label: string
  tone?: keyof typeof toneClasses
  title?: string
  allowShrink?: boolean
}) {
  return <span
    title={title}
    className={`inline-flex${allowShrink ? '' : ' shrink-0'} items-center rounded border px-1.5 py-0.5 text-label font-medium ${toneClasses[tone]}`}
  >
    {label}
  </span>
}
