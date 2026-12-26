/** What a restore or a connection of existing storage would do. */
export function PlanReport({ problems, conflicts, notes }: { problems: string[]; conflicts: string[]; notes: string[] }) {
  const groups = [
    ['Must be solved first', problems, 'text-negative'],
    ['Needs your confirmation', conflicts, 'text-amber'],
    ['Good to know', notes, 'text-muted'],
  ] as const
  return <>
    {groups.filter(([, items]) => items.length).map(([title, items, tone]) => <div key={title}>
      <h4 className={`text-sm font-medium ${tone}`}>{title}</h4>
      <ul className="list-disc space-y-1 pl-5 text-sm">{items.map(item => <li key={item} className="break-words">{item}</li>)}</ul>
    </div>)}
    {!problems.length && !conflicts.length && <p className="text-sm">Nothing on this installation will be replaced.</p>}
  </>
}
