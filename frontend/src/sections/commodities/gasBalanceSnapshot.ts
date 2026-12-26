import type { NaturalGasBalance } from '../../../shared/types/naturalGas.ts'

type Section = keyof NaturalGasBalance['errors']

export type GasBalanceSnapshot = NaturalGasBalance & { stale: Section[] }

export function retainGasBalance(next: NaturalGasBalance, previous: GasBalanceSnapshot | null): GasBalanceSnapshot {
  const snapshot: GasBalanceSnapshot = { ...next, errors: { ...next.errors }, stale: [] }
  if (!previous) return snapshot

  function retain(section: Section, hasPreviousData: boolean) {
    if (!next.errors[section] || !hasPreviousData) return false
    snapshot.errors[section] = null
    snapshot.stale.push(section)
    return true
  }

  if (retain('balance', previous.balance.some(series => series.points.some(point => point.value != null)))) {
    snapshot.balance = previous.balance
    snapshot.balanceMonth = previous.balanceMonth
  }
  if (retain('regionalStorage', previous.regionalStorage.points.some(point =>
    previous.regionalStorage.series.some(({ id }) => typeof point[id] === 'number')))) {
    snapshot.regionalStorage = previous.regionalStorage
  }
  if (retain('generation', previous.generationLatest != null || previous.generation.some(point => point.value != null))) {
    snapshot.generation = previous.generation
    snapshot.generationHourly = previous.generationHourly
    snapshot.generationLatest = previous.generationLatest
  }
  if (retain('benchmarks', previous.benchmarks.some(row =>
    row.henry_hub != null || row.europe != null || row.japan_lng != null))) {
    snapshot.benchmarks = previous.benchmarks
  }
  return snapshot
}
