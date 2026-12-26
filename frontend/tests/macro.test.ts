import test from 'node:test'
import assert from 'node:assert/strict'
import { annualOil, ratio, deriveMacro, loadMacroHistories } from '../src/lib/macro.ts'
import type { EnergyHistory } from '../shared/types/energy.ts'
const history = (id: string, source: string, unit: string, points: Array<{
  date: string;
  value: number | null
}>, extra = {}) => ({
  meta: {
    id,
    country: 'US',
    source,
    source_series_id: id,
    unit,
    frequency: 'annual',
    ...extra
  },
  points
} as EnergyHistory)
const oil = history('oil','Energy Institute','kb/d',[{date:'2020-01-01',value:1}],{product:'total_oil',metric:'consumption'})
test('oil rates convert to annual barrels using leap years, never mass', () => {
  assert.equal(annualOil(oil)[0].value,366000)
  assert.deepEqual(annualOil({...oil,meta:{...oil.meta,unit:'Mt'}}),[])
  const points = Array.from({length:12},(_,i)=>({date:`2020-${String(i+1).padStart(2,'0')}-01`,value:1}))
  const monthly = history('jodi','JODI','kb/d',points,{frequency:'monthly',product:'total_petroleum_products',metric:'consumption'})
  assert.equal(annualOil(monthly)[0].value,366000)
  assert.equal(annualOil({...monthly,points:points.slice(1)})[0].value,null)
  assert.equal(annualOil({...monthly,points:points.map((p,i)=>i===0?{...p,value:null}:p)})[0].value,null)
  assert.throws(()=>annualOil({...monthly,points:[...points,points[0]]}))
})
test('ratios require positive denominator in matching year and preserve zero numerator', () => {
  const points=[{date:'2020-01-01',value:0},{date:'2021-01-01',value:4}]
  assert.deepEqual(ratio(points,[{date:'2020-01-01',value:2}]).map(p=>p.value),[0,null])
  assert.equal(ratio(points,[{date:'2020-01-01',value:0}])[0].value,null)
})
test('derived oil GDP uses constant-price GDP, matching countries and explicit scale', () => {
  const pop=history('SP.POP.TOTL','World Bank','people',[{date:'2020-01-01',value:1000}])
  const gdp=history('NY.GDP.MKTP.KD','World Bank','constant 2015 USD',[{date:'2020-01-01',value:1000000}])
  const result=deriveMacro([oil,pop,gdp])
  assert.equal(result.find(c=>c.id==='oil-capita')?.points[0].value,366)
  assert.equal(result.find(c=>c.id==='oil-gdp')?.points[0].value,366)
  assert.equal(deriveMacro([oil,{...gdp,meta:{...gdp.meta,unit:'USD'}}]).length,0)
  assert.deepEqual(deriveMacro([oil,{...pop,meta:{...pop.meta,country:'CN'}}]),[])
})
test('growth gap uses consecutive average daily rates, removing leap-year effect', () => {
  const h={...oil,points:[{date:'2019-01-01',value:1},{date:'2020-01-01',value:1.1}]}
  const growth=history('NY.GDP.MKTP.KD.ZG','World Bank','%',[{date:'2020-01-01',value:3}])
  assert.ok(Math.abs(deriveMacro([h,growth])[0].points[1].value!-7)<1e-9)
})
test('energy ratios preserve EJ scale and distinguish PPP from market-rate GDP', () => {
  const energy=history('energy','Energy Institute','EJ',[{date:'2020-01-01',value:1}],{product:'all_energy',metric:'consumption'})
  const pop=history('SP.POP.TOTL','World Bank','people',[{date:'2020-01-01',value:1e6}])
  const gdp=history('NY.GDP.MKTP.KD','World Bank','constant 2015 USD',[{date:'2020-01-01',value:1e12}])
  const result=deriveMacro([energy,pop,gdp])
  assert.equal(result.find(c=>c.id==='energy-capita')?.points[0].value,1000)
  assert.equal(result.find(c=>c.id==='energy-intensity')?.points[0].value,1)
})

test('total energy supply is usable with explicit supply labels and never renamed consumption', () => {
  const energy=history('energy','Energy Institute','EJ',[{date:'2020-01-01',value:1}],{product:'all_energy',metric:'supply'})
  const pop=history('SP.POP.TOTL','World Bank','people',[{date:'2020-01-01',value:1e6}])
  const gdp=history('NY.GDP.MKTP.KD','World Bank','constant 2015 USD',[{date:'2020-01-01',value:1e12}])
  const result=deriveMacro([energy,pop,gdp])
  assert.equal(result[0].title,'Total energy supply per capita')
  assert.equal(result[0].points[0].value,1000)
  assert.equal(result[1].title,'Total energy supply intensity / real GDP')
  assert.equal(result[1].points[0].value,1)
  assert.ok(result.every(c=>!c.title.includes('consumption')))
})
test('one failed history leaves independent macro inputs and derived ratios available', async () => {
  const pop=history('SP.POP.TOTL','World Bank','people',[{date:'2020-01-01',value:1000}])
  const bad=history('air','World Bank','passengers',[])
  const inputs=[oil,pop,bad]
  const data=await loadMacroHistories(inputs.map(h=>h.meta),async id=>{
    if(id==='air')throw new Error('Snapshot checksum mismatch')
    return inputs.find(h=>h.meta.id===id)!
  })
  assert.equal(data.histories.length,2)
  assert.deepEqual(data.failures.map(f=>f.id),['air'])
  assert.equal(deriveMacro(data.histories)[0].points[0].value,366)
})
test('invalid physical oil values and calendar months cannot create plausible ratios', () => {
  const denominator=[{date:'2020-01-01',value:Infinity}]
  assert.equal(ratio(oil.points,denominator)[0].value,null)
  assert.equal(annualOil({...oil,points:[{date:'2020-01-01',value:-1}]})[0].value,null)
  assert.equal(annualOil({...oil,points:[{date:'2020-01-01',value:1e308}]})[0].value,null)
  const monthly=history('jodi','JODI','kb/d',[{date:'2020-00-01',value:1}],{frequency:'monthly',product:'total_petroleum_products',metric:'consumption'})
  assert.throws(()=>annualOil(monthly),/Invalid calendar month/)
})

test('monthly oil aggregation weights unequal monthly rates by actual month length', () => {
  const points=Array.from({length:12},(_,i)=>({date:`2020-${String(i+1).padStart(2,'0')}-01`,value:i===0?2:1}))
  const monthly=history('jodi','JODI','kb/d',points,{frequency:'monthly',product:'total_petroleum_products',metric:'consumption'})
  assert.equal(annualOil(monthly)[0].value,397000)
})
