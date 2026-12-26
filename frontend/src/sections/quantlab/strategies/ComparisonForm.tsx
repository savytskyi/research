import { useState } from 'react'
import { ContentPanel } from '../../../components/ContentPanel'
import { button } from '../../../components/ResearchControls'
import { timeframes, type ResearchInstrument } from '../../../lib/quantlabResearch.ts'
import { cleaned, defaultStrategy, fromTemplate, retargeted, type BacktestRequest, type SavedStrategy, type StrategyTemplate } from '../../../lib/quantlabStrategies.ts'
import { Group, Labelled, TimeframePicker } from '../research/Fields'
import { InstrumentPicker } from '../research/InstrumentPicker'

export const maxRuns = 12

/** Chosen strategies on chosen markets and timeframes. Each combination is one ordinary backtest. */
export function ComparisonForm({ saved, templates, instruments, running, onRun }: {
  saved: SavedStrategy[]; templates: StrategyTemplate[]; instruments: ResearchInstrument[]; running: boolean; onRun: (requests: BacktestRequest[]) => void
}) {
  const [chosen, setChosen] = useState<string[]>([])
  const [markets, setMarkets] = useState<string[]>([])
  const [frames, setFrames] = useState<string[]>([])
  const [from, setFrom] = useState('')
  const sources = [
    ...saved.flatMap(item => [...item.versions].reverse().map(({ version, strategy }) => ({ key: `${item.id}:${version}`, label: `${item.name} v${version}`, group: 'Saved strategies',
      request: { strategy, name: item.name, strategy_id: item.id, strategy_version: version } as BacktestRequest }))),
    ...templates.map(item => ({ key: item.id, label: item.name, group: 'Conventional examples', request: { strategy: fromTemplate(item, defaultStrategy), name: item.name } as BacktestRequest })),
  ]
  const requests = sources.filter(item => chosen.includes(item.key)).flatMap(({ request }) =>
    (markets.length ? markets : [request.strategy.instrument]).flatMap(instrument => (frames.length ? frames : [request.strategy.timeframe]).map(timeframe => {
      const strategy = cleaned(retargeted(request.strategy, { instrument, timeframe }))
      const moved = strategy.instrument !== request.strategy.instrument || strategy.timeframe !== request.strategy.timeframe || Boolean(from)
      // A changed copy is not the saved version, so it does not carry its ID.
      return moved ? { strategy: from ? { ...strategy, from } : strategy, name: request.name } : { ...request, strategy }
    })))
  const supported = new Set(instruments.filter(item => markets.includes(item.id)).flatMap(item => item.timeframes))
  return <ContentPanel title="Compare strategies" subtitle={`Choose strategies, and optionally the markets and timeframes to test them on. Up to ${maxRuns} runs.`}>
    <form className="space-y-4" onSubmit={event => {
      event.preventDefault()
      if (requests.length && requests.length <= maxRuns) onRun(requests)
    }}>
      <div className="grid gap-4 sm:grid-cols-2">{['Saved strategies', 'Conventional examples'].map(group => {
        const items = sources.filter(item => item.group === group)
        return items.length ? <Group key={group} label={group}><ul className="max-h-48 space-y-1 overflow-y-auto">{items.map(item => <li key={item.key}>
          <label className="flex items-center gap-2 text-xs text-foreground"><input type="checkbox" checked={chosen.includes(item.key)}
            onChange={event => setChosen(event.target.checked ? [...chosen, item.key] : chosen.filter(key => key !== item.key))} />{item.label}</label></li>)}</ul></Group> : null
      })}</div>
      <div className="grid gap-4 xl:grid-cols-2">
        <Group label="Instruments" hint="None chosen: each strategy keeps its own.">
          <InstrumentPicker instruments={instruments} selected={markets} onAdd={ids => setMarkets([...new Set([...markets, ...ids])].slice(0, maxRuns))} onRemove={ids => setMarkets(markets.filter(id => !ids.includes(id)))} />
        </Group>
        <Group label="Timeframes" hint="None chosen: each strategy keeps its own.">
          <TimeframePicker options={timeframes} supported={markets.length ? supported : new Set(timeframes)} multiple value={frames} onChange={setFrames} />
        </Group>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <Labelled label="Common start"><input type="date" className="research-control rounded-panel border border-line bg-elevated px-2.5 text-body text-foreground" value={from} onChange={event => setFrom(event.target.value)} /></Labelled>
        <button type="submit" className={button} disabled={running || !requests.length || requests.length > maxRuns}>Run {requests.length || ''} {requests.length === 1 ? 'backtest' : 'backtests'}</button>
        {requests.length > maxRuns ? <span className="text-xs text-amber">{requests.length} runs are too many. Choose fewer strategies, instruments or timeframes.</span> : null}
      </div>
    </form>
  </ContentPanel>
}
