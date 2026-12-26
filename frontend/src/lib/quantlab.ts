export const quantLabModes = {
  conditional: 'Conditional returns',
  events: 'Event studies',
  cross: 'Cross-market',
  strategy: 'Strategy test',
  analogs: 'Historical analogs',
  cl_options: 'CL options indicators',
}
export type QuantLabMode = keyof typeof quantLabModes

export const quantLabInitial = {
  market: 'CL', indicator: 'momentum', start: '2025-01-01', end: '', mode: 'threshold', op: 'below', threshold: '0',
  horizon: '5', exploratory: '0', exit_op: 'hold', exit_threshold: '0', side: 'long', bps: '5', other: 'NG', window: '60', event: 'eia_wpsr',
  price_provenance: 'strict',
  forecast_region: 'us', validation_start: '', validation_mode: 'fixed', family_horizons: '', target_date: '', analog_comparison: 'release', features: '',
}
export type QuantLabForm = typeof quantLabInitial

const fields = {
  conditional: ['indicator', 'mode', 'op', 'threshold', 'horizon', 'exploratory'],
  events: ['event'], cross: ['other', 'window'],
  strategy: ['indicator', 'mode', 'op', 'threshold', 'horizon', 'side', 'bps', 'exit_op', 'exit_threshold'],
  analogs: ['indicator', 'horizon', 'target_date'],
  cl_options: ['validation_start'],
} as const

export function quantLabParameters(study: QuantLabMode, form: QuantLabForm): Record<string, string> {
  const params: Record<string, string> = { study }
  for (const field of ['market', 'start', 'end', ...fields[study]] as const) {
    if (form[field]) params[field] = form[field]
  }
  if (study === 'events' || study === 'cross') params.provenance = form.price_provenance
  if ((study === 'conditional' || study === 'strategy') && form.indicator.startsWith('gfs_')) params.forecast_region = form.forecast_region
  if (study === 'strategy' || (study === 'conditional' && form.validation_start && form.validation_mode === 'walk_forward')) {
    if (params.indicator === 'cot') params.indicator = 'momentum'
    if (study === 'conditional') params.exploratory = '0'
  }
  if ((study === 'conditional' || study === 'strategy') && form.validation_start) {
    params.validation_start = form.validation_start
    if (study === 'conditional') params.validation_mode = form.validation_mode
  }
  if (study === 'conditional' && form.family_horizons) {
    const family = new Set([form.horizon, ...form.family_horizons.split(',')])
    if (family.size > 1) params.family_horizons = [...family].sort((a, b) => Number(a) - Number(b)).join(',')
  }
  if (study === 'cl_options') params.market = 'CL'
  if (study === 'analogs') {
    if (form.analog_comparison === 'market') {
      delete params.indicator
      params.features = form.features
    } else {
      params.market = form.indicator === 'gas' ? 'NG' : 'CL'
    }
  }
  return params
}

export function quantLabSavedForm(params: Record<string, string>, study: QuantLabMode): QuantLabForm {
  const form = { ...quantLabInitial }
  for (const field of Object.keys(form) as Array<keyof QuantLabForm>) {
    if (typeof params[field] === 'string') form[field] = params[field]
  }
  if (study === 'analogs' && params.features) form.analog_comparison = 'market'
  if (study === 'events' || study === 'cross') {
    if (params.provenance) form.price_provenance = params.provenance
  } else if (params.provenance) {
    form.exploratory = params.provenance === 'reconstructed' ? '1' : '0'
  }
  if (study === 'conditional') form.family_horizons = form.family_horizons.split(',').filter(h => h !== form.horizon).join(',')
  return form
}
