export type InstrumentChoice = {
  key: string; id: string; symbol: string; name: string; venue?: string | null
  kind?: string; currency?: string; providers?: string[]; unavailable?: string | null
}
export type BrokerListing = { symbol: string; name: string; venue: string; conId: number }
export type Discovery = { instruments?: InstrumentChoice[]; choices?: BrokerListing[] }

const venues: Record<string, string> = {
  NASDAQ: 'XNAS', NYSE: 'XNYS', ARCA: 'ARCX', NYSEARCA: 'ARCX',
  AMEX: 'XASE', NYSEAMERICAN: 'XASE', CBOE: 'BATS', BZX: 'BATS'
}
const months = 'FGHJKMNQUVXZ'
const futureMonth = /^([A-Z][A-Z0-9]*)(?:[: ](\d{4})-?(0[1-9]|1[0-2])|([FGHJKMNQUVXZ])(\d{2}))$/

function normalized(value: string) {
  return value.trim().toUpperCase().replace(/\s+/g, ' ')
}

export function exactFuture(value: string, products: string[]) {
  const match = futureMonth.exec(normalized(value).replace(/^FUTURE:/, ''))
  if (!match || !products.includes(match[1])) return null
  const [, product, year, month, code, shortYear] = match
  const delivery = year ? year + month : `20${shortYear}${String(months.indexOf(code) + 1).padStart(2, '0')}`
  return { key: `future:${product}:${delivery}`, id: `${product}:${delivery}`,
    symbol: `${product} ${delivery}`, name: 'Futures delivery', kind: 'future', providers: ['ibkr'] }
}

function lookupKey(value: string): string {
  const token = normalized(value)
  const qualified = /^([A-Z]+):(.+)$/.exec(token)
  if (qualified) return `${venues[qualified[1]] ?? qualified[1]}:${lookupKey(qualified[2])}`
  return token.replace(/^([A-Z]{1,5})[ .-]([A-Z])$/, '$1.$2')
}

export function instrumentIndex(catalog: InstrumentChoice[]) {
  const index = new Map<string, InstrumentChoice[]>()
  for (const row of catalog) {
    const aliases = new Set([row.key, row.id, row.symbol].map(lookupKey))
    if (row.venue) aliases.add(lookupKey(`${row.venue}:${row.symbol}`))
    for (const alias of aliases) {
      const matches = index.get(alias) ?? []
      matches.push(row)
      index.set(alias, matches)
    }
  }
  return index
}

export function tickerList(input: string, known: (symbol: string) => boolean) {
  const symbols = new Map<string, string>()
  // Tabs and line breaks mark spreadsheet cells. Within a cell, prefer known
  // multi-word symbols before treating spaces as ticker delimiters.
  for (const cell of input.split(/[,;\t\r\n]+/)) {
    const words = normalized(cell).match(/"[^"]+"|\S+/g) ?? []
    for (let i = 0; i < words.length; i++) {
      let symbol = words[i].replace(/^"|"$/g, '')
      const pair = `${symbol} ${words[i + 1] ?? ''}`
      if (i + 1 < words.length && (
        known(pair) || (!known(symbol) && !known(words[i + 1]) && /^[A-Z]{1,5} [A-Z]$/.test(pair))
      )) {
        symbol = pair
        i++
      }
      if (symbol) symbols.set(lookupKey(symbol), symbol)
    }
  }
  return [...symbols.values()]
}

export const tickerKey = lookupKey
export const discoverableTicker = /^(?:[A-Z]{2,12}:)?[A-Z]{1,6}(?:[ .-][A-Z])?$/
