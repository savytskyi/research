import type { KeyboardEvent } from 'react'

/** Props of a table row that opens something: by click, and with Enter or Space for keyboard users. */
export function rowAction(act: () => void, expanded?: boolean) {
  return {
    tabIndex: 0,
    'aria-expanded': expanded,
    onClick: act,
    onKeyDown(event: KeyboardEvent<HTMLTableRowElement>) {
      // Keys pressed in a control inside the row belong to that control.
      if (event.target !== event.currentTarget || (event.key !== 'Enter' && event.key !== ' ')) return
      event.preventDefault()
      act()
    },
  }
}
