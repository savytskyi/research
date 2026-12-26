import type { Message, ToolStep, Usage } from './api.ts'

export type Part = { kind: 'text'; text: string } | { kind: 'tools'; steps: ToolStep[] }
export type Answer = { parts: Part[]; model?: string; usage?: Usage; stop?: string; stopped?: boolean }
export type Exchange = { question: string; answer: Answer }

/** Append text, joining it to the text that is being written. */
export function withText(parts: Part[], delta: string): Part[] {
  const last = parts.at(-1)
  return last?.kind === 'text' ? [...parts.slice(0, -1), { kind: 'text', text: last.text + delta }] : [...parts, { kind: 'text', text: delta }]
}

/** Add a tool call, or complete the one that is running. */
export function withStep(parts: Part[], step: ToolStep): Part[] {
  const known = parts.some(part => part.kind === 'tools' && part.steps.some(item => item.id === step.id && item.ok === undefined))
  if (known) {
    return parts.map(part => part.kind === 'tools' ? { ...part, steps: part.steps.map(item => item.id === step.id && item.ok === undefined ? { ...item, ...step } : item) } : part)
  }
  const last = parts.at(-1)
  return last?.kind === 'tools' ? [...parts.slice(0, -1), { kind: 'tools', steps: [...last.steps, step] }] : [...parts, { kind: 'tools', steps: [step] }]
}

/** Group stored messages into questions with everything that answered them. */
export function exchanges(messages: Message[]): Exchange[] {
  const result: Exchange[] = []
  for (const message of messages) {
    if (message.role === 'user') {
      result.push({ question: message.text ?? '', answer: { parts: [] } })
      continue
    }
    const answer = result.at(-1)?.answer
    if (!answer) continue
    if (message.role === 'tool') answer.parts.push({ kind: 'tools', steps: message.results ?? [] })
    else {
      if (message.text) answer.parts = withText(answer.parts, message.text)
      Object.assign(answer, { model: message.model, usage: message.usage, stop: message.stop, stopped: message.stopped })
    }
  }
  return result
}

export type Reference = { key: string; title: string; source: string; latest?: string }

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)

/** Series and pages named by the tool results, so an answer shows where its numbers come from. */
export function references(parts: Part[]): { series: Reference[]; pages: string[] } {
  const series = new Map<string, Reference>()
  const pages = new Set<string>()
  const visit = (value: unknown, depth: number) => {
    if (depth > 5) return
    if (Array.isArray(value)) return value.slice(0, 40).forEach(item => visit(item, depth + 1))
    if (!isRecord(value)) return
    const { id, title, name, source, latest, page } = value
    const label = title ?? name
    if (typeof id === 'string' && typeof source === 'string' && typeof label === 'string' && 'basis' in value) {
      series.set(id, { key: id, title: label, source, latest: typeof latest === 'string' ? latest : undefined })
    }
    if (typeof page === 'string' && /^\/[a-z]/.test(page)) pages.add(page)
    Object.values(value).forEach(item => visit(item, depth + 1))
  }
  for (const part of parts) if (part.kind === 'tools') for (const step of part.steps) if (step.ok) visit(step.local, 0)
  return { series: [...series.values()].slice(0, 20), pages: [...pages].slice(0, 6) }
}

export function answerText(answer: Answer) {
  return answer.parts.flatMap(part => part.kind === 'text' ? [part.text] : []).join('\n\n')
}
