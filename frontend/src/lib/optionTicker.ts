export function optionTicker(id: string) {
  const match = /^(symbol|fund)-us-([a-z]{1,6}|[a-z]{1,5}-[a-z])$/.exec(id)
  return match ? { kind: match[1] === 'fund' ? 'etf' : 'stock', symbol: match[2].toUpperCase().replace('-', ' ') } : null
}
