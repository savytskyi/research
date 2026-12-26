import type { LiquidityBook } from '@savytskyi/charts/market-depth'

export type LiquidityPayload = {
  levels: string
  tick_size: number | null
}

export function decodeLiquidity(payload: LiquidityPayload, columns: number, records: DataView): LiquidityBook {
  const levels: LiquidityBook['columns'] = Array.from({ length: columns * 4 }, () => [])
  for (let offset = 0; offset < records.byteLength; offset += 20) {
    levels[records.getUint32(offset, true)].push({
      price: records.getFloat64(offset + 4, true),
      quantity: records.getFloat64(offset + 12, true),
    })
  }
  for (const column of levels) column.sort((a, b) => a.price - b.price)
  return { columns: levels, tickSize: payload.tick_size }
}
