import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { isUnavailable, useOptions, type OptionsParams } from '../../hooks/useOptions'
import { COMPARE_PRESETS, defaultExpiry, expiryKey, type CompareChoice, type ComparePreset, type StrikeWindow, STRIKE_WINDOWS } from '../../lib/optionsFlow'
import type { OptionsExpiry, OptionsFuture, OptionsSnapshotRow } from '../../../shared/types/optionsAnalytics'

export type StrikeSelection = { strike: number; right: 'C' | 'P' }

type Filters = { future: string | null; expiry: string | null; asOf: string | null; compare: CompareChoice; customDate: string; window: StrikeWindow }

type OptionsFlowState = {
  symbol: string
  priceUnit: string
  exerciseStyle: string | null
  filters: Filters
  setFilter: <K extends keyof Filters>(key: K, value: Filters[K]) => void
  futures: OptionsFuture[]
  expiries: OptionsExpiry[]
  snapshots: OptionsSnapshotRow[]
  future: OptionsFuture | null
  expiry: OptionsExpiry | null
  catalogLoading: boolean
  catalogError: string | null
  unavailable: string | null
  /** future / expiry / class / as_of of every expiry-scoped request; null until resolved. */
  base: OptionsParams | null
  /** `compare` parameter: a preset or the custom date (custom without a date falls back to previous). */
  compare: string
  /** For routes that only take presets (movers, chain columns): the custom date maps to null. */
  comparePreset: ComparePreset | null
  strike: StrikeSelection | null
  openStrike: (strike: number, right: 'C' | 'P') => void
  closeStrike: () => void
}

const Context = createContext<OptionsFlowState | null>(null)

export function useOptionsFlow() {
  const value = useContext(Context)
  if (!value) throw new Error('useOptionsFlow must be used inside OptionsFlowProvider')
  return value
}

const COMPARE_CHOICES: CompareChoice[] = [...COMPARE_PRESETS, 'custom']
const OWN_KEYS = ['future', 'expiry', 'as_of', 'compare', 'date', 'window']

function initialFilters(params: URLSearchParams): Filters {
  const compare = params.get('compare') as CompareChoice | null
  const window = params.get('window') as StrikeWindow | null
  return {
    future: params.get('future'),
    expiry: params.get('expiry'),
    asOf: params.get('as_of'),
    compare: compare && COMPARE_CHOICES.includes(compare) ? compare : 'previous',
    customDate: params.get('date') ?? '',
    window: window && STRIKE_WINDOWS.some(item => item.value === window) ? window : '20'
  }
}

/** Shared filters of every Options Flow page; mirrored into the URL so a view can be shared or reloaded. */
export function OptionsFlowProvider({ children, symbol = 'CL' }: { children: React.ReactNode; symbol?: string }) {
  const [search, setSearch] = useSearchParams()
  const [filters, setFilters] = useState<Filters>(() => initialFilters(search))
  const [strike, setStrike] = useState<StrikeSelection | null>(null)

  const setFilter = useCallback(<K extends keyof Filters>(key: K, value: Filters[K]) => {
    if (key === 'future' || key === 'expiry') setStrike(null)
    setFilters(current => {
      const next = { ...current, [key]: value }
      // A snapshot belongs to one expiry: changing the future or expiry returns to the latest snapshot.
      if (key === 'future') {
        next.expiry = null
        next.asOf = null
      }
      if (key === 'expiry') next.asOf = null
      return next
    })
  }, [])

  const futuresQuery = useOptions('futures', symbol === 'CL' ? {} : { symbol })
  const catalog = futuresQuery.data && !isUnavailable(futuresQuery.data) ? futuresQuery.data : null
  const futures = useMemo(() => futuresQuery.data && !isUnavailable(futuresQuery.data) ? futuresQuery.data.futures : [], [futuresQuery.data])
  const live = futures.filter(f => f.position != null)
  const commodity = symbol === 'CL' ? {} : { symbol }
  const future = futures.find(f => f.local_symbol === filters.future) ?? live.find(f => f.expiries_with_data > 0) ?? live[0] ?? futures[0] ?? null

  const expiriesQuery = useOptions('expiries', future ? { ...commodity, future: future.local_symbol } : null)
  const expiries = useMemo(() => expiriesQuery.data && !isUnavailable(expiriesQuery.data) && expiriesQuery.data.future.local_symbol === future?.local_symbol
    ? expiriesQuery.data.expiries : [], [expiriesQuery.data, future?.local_symbol])
  const expiry = expiries.find(e => expiryKey(e) === filters.expiry) ?? defaultExpiry(expiries)

  const expiryParams = future && expiry ? { ...commodity, future: future.local_symbol, expiry: expiry.expiry, class: expiry.trading_class } : null
  const snapshotsQuery = useOptions('snapshots', expiryParams ? { ...expiryParams, limit: 200 } : null)
  const snapshots = snapshotsQuery.data && !isUnavailable(snapshotsQuery.data) && snapshotsQuery.data.expiry?.expiry === expiry?.expiry ? snapshotsQuery.data.snapshots : []

  const pSymbol = expiryParams?.symbol
  const pFuture = expiryParams?.future
  const pExpiry = expiryParams?.expiry
  const pClass = expiryParams?.class
  const base = useMemo(
    () => pFuture && pExpiry && pClass
      ? { ...(pSymbol ? { symbol: pSymbol } : {}), future: pFuture, expiry: pExpiry, class: pClass, as_of: filters.asOf }
      : null,
    [pSymbol, pFuture, pExpiry, pClass, filters.asOf]
  )
  const compare = filters.compare === 'custom' ? (filters.customDate || 'previous') : filters.compare
  const comparePreset = filters.compare === 'custom' ? null : filters.compare

  useEffect(() => {
    // Keys of other views (the Gamma page's g* parameters) are kept.
    const next = new URLSearchParams(search)
    for (const key of OWN_KEYS) next.delete(key)
    if (future) next.set('future', future.local_symbol)
    if (expiry) next.set('expiry', expiryKey(expiry))
    if (filters.asOf) next.set('as_of', filters.asOf)
    if (filters.compare !== 'previous') next.set('compare', filters.compare)
    if (filters.compare === 'custom' && filters.customDate) next.set('date', filters.customDate)
    if (filters.window !== '20') next.set('window', filters.window)
    next.sort()
    if (next.toString() !== search.toString()) setSearch(next, { replace: true })
  }, [future, expiry, filters, search, setSearch])

  const unavailable = [futuresQuery.data, expiriesQuery.data].find(isUnavailable)?.detail ?? null
  const value: OptionsFlowState = {
    symbol, priceUnit: catalog?.price_unit ?? (symbol === 'CL' || symbol === 'MCL' ? 'USD/barrel' : 'IBKR price units'),
    exerciseStyle: expiry ? catalog?.exercise_styles?.[expiry.trading_class] ?? null : null,
    filters, setFilter, futures, expiries, snapshots, future, expiry, base, compare, comparePreset, unavailable,
    catalogLoading: futuresQuery.loading || (future != null && expiriesQuery.loading && !expiries.length),
    catalogError: futuresQuery.error || expiriesQuery.error,
    strike,
    openStrike: useCallback((value: number, right: 'C' | 'P') => setStrike({ strike: value, right }), []),
    closeStrike: useCallback(() => setStrike(null), [])
  }
  return <Context.Provider value={value}>{children}</Context.Provider>
}

/** Overview of the selected expiry; shared by the filter bar (resolved dates, completeness) and the Overview page. */
export function useOverview() {
  const { base, compare } = useOptionsFlow()
  return useOptions('overview', base ? { ...base, compare, top: 8 } : null)
}
