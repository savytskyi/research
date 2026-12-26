export type BankGroup = 'us' | 'non_us' | 'total'
export type BankReportKind = 'futures' | 'gross_options'
export type BankInstrument = 'futures' | 'calls' | 'puts'

export type BankExposure = {
  long: number | null
  short: number | null
  net: number | null
  longShare: number | null
  shortShare: number | null
  netShare: number | null
}

export type BankReport = {
  date: string
  scheduledPublication: string | null
  firstSeen: string | null
  sourceUrl: string | null
  openInterest: Partial<Record<BankInstrument, number | null>>
  groups: Partial<Record<BankGroup, Partial<Record<BankInstrument, BankExposure>>>>
}

export type BankParticipation = Record<BankReportKind, BankReport[]>
