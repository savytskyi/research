import { DataFreshness } from './DataFreshness'

export function Panel({ title, aside, children, className = '', id, sectionId, sources, inputs, bodyClassName }: {
  title: string;
  aside?: React.ReactNode;
  sources?: string[];
  children: React.ReactNode;
  className?: string;
  id?: string;
  sectionId?: string;
  inputs?: string[];
  bodyClassName?: string
}) {
  return (
    <section id={sectionId} aria-labelledby={id} className={`min-w-0 rounded-panel border border-edge bg-panel ${className}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-stack gap-y-1 border-b border-edge px-panel py-2">
        <h2 id={id} className="text-section font-semibold text-foreground">{title}</h2>
        {aside ? <div className="text-label text-muted">{aside}</div> : null}
        {inputs?.length ? <DataFreshness inputs={inputs} className="basis-full" /> : sources?.length ? <DataFreshness sources={sources} className="basis-full" /> : null}
      </div>
      {bodyClassName ? <div className={bodyClassName}>{children}</div> : children}
    </section>
  )
}
