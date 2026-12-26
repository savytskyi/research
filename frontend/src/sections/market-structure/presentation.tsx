// Validated against the dark panel surface (dataviz validator): latest blue, earlier curves amber (dashed) and magenta (dotted).
export const SERIES = ['#2a9fc9', '#b87c14', '#d55181']
export const DASH = [undefined, '6 3', '2 3']

/** Secondary methodology and explanations, collapsed by default. Its content stays in the page (and in search) when closed. */
export function Fold({ label, children, className = '' }: { label: string; children: React.ReactNode; className?: string }) {
  return (
    <details className={`group text-[10px] leading-4 text-muted ${className}`}>
      <summary className="cursor-pointer list-none select-none hover:text-subtle [&::-webkit-details-marker]:hidden">
        <span aria-hidden className="mr-1 inline-block transition-transform group-open:rotate-90">›</span>{label}
      </summary>
      <div className="mt-1 space-y-1 border-l border-edge pl-3">{children}</div>
    </details>
  )
}
