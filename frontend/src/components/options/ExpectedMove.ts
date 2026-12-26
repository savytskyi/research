export function moveLabel(value: number | null | undefined, unit?: string, symmetric = true) {
  if (value == null) return '—'
  if (unit == null) return `${symmetric ? '±' : ''}$${value.toFixed(2)}`
  const digits = unit === 'USD/lb' || unit === 'USD/MMBtu' ? 4 : 2
  return `${symmetric ? '±' : ''}${value.toFixed(digits)} ${unit}`
}
