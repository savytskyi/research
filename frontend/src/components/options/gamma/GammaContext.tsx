import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { isUnavailable, useOptions, type OptionsParams } from '../../../hooks/useOptions'
import {
  compareParam, comparisonKey, DEFAULT_SCENARIO, displayContract, expiryParams, focusContract, GAMMA_SCENARIOS, gammaExpiryKey,
  gammaViewKey, parseGammaExpiry, parseGammaView, rankedLabel, type GammaCompareChoice, type GammaExpiry, type GammaScenarioId,
  type GammaView
} from '../../../lib/optionsGamma'
import { STRIKE_WINDOWS, type StrikeWindow } from '../../../lib/optionsFlow'
import type { GammaContractRow, GammaContractsResponse } from '../../../../shared/types/optionsGamma'
import { useOptionsFlow } from '../OptionsFlowContext'

type Selection = {
  view: GammaView
  expiry: GammaExpiry
  /** Trading date of a past snapshot; null = latest. */
  snapshotDate: string | null
  compare: GammaCompareChoice
  customDate: string
  scenario: GammaScenarioId
  window: StrikeWindow
}

type GammaState = Selection & {
  set: <K extends keyof Selection>(key: K, value: Selection[K]) => void
  contracts: GammaContractsResponse | null
  contractsQuery: { loading: boolean; error: string | null }
  /** Actual contract behind strike-level panels (see focusContract). */
  focus: string | null
  focusRow: GammaContractRow | null
  /** as_of of every one-snapshot request (null = latest). */
  asOf: string | null
  /** future + option expiry + as_of of the focus contract; null until the contract is known. */
  focusParams: OptionsParams | null
  /** `compare` list for gamma-compare / gamma-walls, and the key of the chosen comparison (null: custom without a date). */
  compareList: string
  compareKey: string | null
  /** CLX6 -> CLX26 / "Front · CLX26". */
  code: (local: string | null | undefined) => string
  label: (rank: number | null | undefined, local: string | null | undefined) => string
}

const Context = createContext<GammaState | null>(null)

export function useGamma() {
  const value = useContext(Context)
  if (!value) throw new Error('useGamma must be used inside GammaProvider')
  return value
}

const OWN_KEYS = ['gview', 'gexp', 'gdate', 'gcmp', 'gcustom', 'gscn', 'gwin']
const COMPARES: GammaCompareChoice[] = ['prior', 'previous', '1w', '1m', 'custom']

function initial(params: URLSearchParams): Selection {
  const compare = params.get('gcmp') as GammaCompareChoice | null
  const scenario = params.get('gscn') as GammaScenarioId | null
  const window = params.get('gwin') as StrikeWindow | null
  const view = parseGammaView(params.get('gview'))
  return {
    view,
    expiry: view.kind === 'aggregate' ? null : parseGammaExpiry(params.get('gexp')),
    snapshotDate: /^\d{4}-\d{2}-\d{2}$/.test(params.get('gdate') ?? '') ? params.get('gdate') : null,
    compare: compare && COMPARES.includes(compare) ? compare : 'previous',
    customDate: params.get('gcustom') ?? '',
    scenario: scenario && GAMMA_SCENARIOS.some(item => item.value === scenario) ? scenario : DEFAULT_SCENARIO,
    window: window && STRIKE_WINDOWS.some(item => item.value === window) ? window : '20'
  }
}

/** Gamma page selectors, mirrored into g* URL parameters (the shared Options Flow filters keep theirs). */
export function GammaProvider({ children }: { children: React.ReactNode }) {
  const [search, setSearch] = useSearchParams()
  const [selection, setSelection] = useState<Selection>(() => initial(search))
  const { futures } = useOptionsFlow()

  const set = useCallback(<K extends keyof Selection>(key: K, value: Selection[K]) => {
    setSelection(current => {
      const next = { ...current, [key]: value }
      // Option expiries belong to one contract; the aggregate has none.
      if (key === 'view') next.expiry = null
      return next
    })
  }, [])

  const asOf = selection.snapshotDate ? `${selection.snapshotDate}T23:59:59Z` : null
  const query = useOptions('gamma-contracts', { as_of: asOf })
  const contracts = query.data && !isUnavailable(query.data) ? query.data : null
  const focus = focusContract(selection.view, contracts?.contracts ?? [])
  const focusRow = contracts?.contracts.find(row => row.contract === focus) ?? null
  // An expiry of another contract (after a roll or a snapshot change) falls back to All instead of a 404.
  const listed = !focusRow || !selection.expiry || focusRow.option_expiries.some(item => item.option_expiry === selection.expiry!.expiry && item.trading_class === selection.expiry!.tradingClass)
  const expiry = selection.view.kind === 'aggregate' || !listed ? null : selection.expiry
  const focusParams = useMemo(() => focus ? { future: focus, ...expiryParams(expiry), as_of: asOf } : null, [focus, expiry, asOf])

  const months = useMemo(() => new Map(futures.map(item => [item.local_symbol, item.contract_month])), [futures])
  const code = useCallback((local: string | null | undefined) => displayContract(local, months), [months])
  const label = useCallback((rank: number | null | undefined, local: string | null | undefined) => rankedLabel(rank, local, months), [months])

  useEffect(() => {
    const next = new URLSearchParams(search)
    for (const key of OWN_KEYS) next.delete(key)
    if (selection.view.kind !== 'aggregate') next.set('gview', gammaViewKey(selection.view))
    if (expiry) next.set('gexp', gammaExpiryKey(expiry))
    if (selection.snapshotDate) next.set('gdate', selection.snapshotDate)
    if (selection.compare !== 'previous') next.set('gcmp', selection.compare)
    if (selection.compare === 'custom' && selection.customDate) next.set('gcustom', selection.customDate)
    if (selection.scenario !== DEFAULT_SCENARIO) next.set('gscn', selection.scenario)
    if (selection.window !== '20') next.set('gwin', selection.window)
    next.sort()
    if (next.toString() !== search.toString()) setSearch(next, { replace: true })
  }, [selection, expiry, search, setSearch])

  const customDate = selection.compare === 'custom' ? selection.customDate : ''
  const value: GammaState = {
    ...selection, expiry, set, contracts, contractsQuery: { loading: query.loading, error: query.error }, focus, focusRow, asOf, focusParams,
    compareList: compareParam(customDate), compareKey: comparisonKey(selection.compare, customDate), code, label
  }
  return <Context.Provider value={value}>{children}</Context.Provider>
}
