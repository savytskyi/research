import type { ReactNode } from 'react'

export function StudyPanel({ title, children }: { title: string; children: ReactNode }) {
  return <section className="space-y-3 rounded-lg border border-edge bg-panel p-4">
    <h2 className="text-sm font-semibold text-foreground">{title}</h2>{children}
  </section>
}
