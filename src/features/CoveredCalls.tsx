import {Fragment, useMemo, useState} from 'react';
import watchlists from '../../config/watchlists.json';
import type {OptionCandidate} from '../lib/types';
import {formatCurrency, formatNumber} from '../lib/format';
import {coveredCallRows, DEFAULT_CALL_FILTERS, filterCalls, snapshotIsStale, type CallFilters} from '../lib/coveredCalls';

const dash='—';
const percent=(value:number|null,digits=1)=>value===null?dash:`${value.toFixed(digits)}%`;
const FIELDS:{label:string;min:keyof CallFilters;max:keyof CallFilters;step:number}[]=[
 {label:'到期天數 DTE',min:'dteMin',max:'dteMax',step:1},
 {label:'Delta',min:'deltaMin',max:'deltaMax',step:0.05},
 {label:'價外 % OTM',min:'otmMin',max:'otmMax',step:1},
];

export function CoveredCalls({options,quoteAt}:{options:OptionCandidate[];quoteAt:string|null}){
 const tickers=watchlists.covered_call;
 const [ticker,setTicker]=useState(tickers[0]??'');
 const [filters,setFilters]=useState(DEFAULT_CALL_FILTERS);
 const [showAll,setShowAll]=useState(false);
 const all=useMemo(()=>coveredCallRows(options,ticker),[options,ticker]);
 const rows=useMemo(()=>showAll?all:filterCalls(all,filters),[all,filters,showAll]);
 const expirations=[...new Set(rows.map(row=>row.expiration))];
 const sample=options.find(row=>row.ticker===ticker);
 const price=sample?.underlyingPrice;
 const quoteTime=sample?.quoteTimeEt?`${sample.quoteTimeEt.slice(5,16).replace('-','/')} 美東 ET`:quoteAt?new Intl.DateTimeFormat('zh-TW',{timeZone:'America/New_York',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(new Date(quoteAt))+' 美東 ET':'未知';
 const stale=snapshotIsStale(quoteAt);
 return <section className="wideWorkspace coveredCalls">
  <div className="sectionHead"><div><h2>{ticker} 賣 Call · Covered call</h2><p>股價 {price?formatCurrency(price):dash}　·　報價時間 Quote {quoteTime}</p></div>
   {tickers.length>1&&<label>標的 Ticker<select value={ticker} onChange={e=>setTicker(e.target.value)}>{tickers.map(t=><option key={t}>{t}</option>)}</select></label>}</div>
  {stale&&<p className="notice warning" role="status">行情可能已過期 · Stale data。這是 {quoteTime} 的報價，下單前請以券商即時報價為準。</p>}
  <div className="filterBar callFilters">
   {FIELDS.map(field=><fieldset key={field.label} disabled={showAll}><legend>{field.label}</legend>
    {([field.min,field.max]).map((key,i)=><input key={key} type="number" inputMode="decimal" step={field.step} aria-label={`${field.label} ${i?'上限 max':'下限 min'}`} value={Number.isNaN(filters[key])?'':filters[key]} onChange={e=>setFilters({...filters,[key]:e.target.valueAsNumber})}/>)}
   </fieldset>)}
   <button type="button" onClick={()=>{setFilters(DEFAULT_CALL_FILTERS);setShowAll(false);}}>還原預設 Reset</button>
   <button type="button" className={showAll?'active':''} aria-pressed={showAll} onClick={()=>setShowAll(!showAll)}>顯示全部 Show all</button>
  </div>
  <p className="sourceLine">顯示 {rows.length}／{all.length} 張合約。權利金與年化都用 Bid 計算，年化以目前股價為分母，未扣手續費。沒有有效買賣價的合約不會出現在快照中。</p>
  {!rows.length?<div className="emptyState"><h3>{all.length?'沒有符合篩選的 Call':`快照裡沒有 ${ticker} 的 Call`}</h3><p>{all.length?'放寬條件，或按「顯示全部」。':'等下一次抓取完成後重新載入。'}</p></div>:
  <div className="tableWrap"><table><thead><tr><th>履約價 Strike</th><th>價外 % OTM</th><th>Delta</th><th>IV</th><th>Bid / Ask</th><th>價差 Spread</th><th>權利金／口 Premium</th><th>年化 Annualized</th><th>OI</th><th>成交量 Volume</th></tr></thead>
   <tbody>{expirations.map(expiration=>{const group=rows.filter(row=>row.expiration===expiration);return <Fragment key={expiration}>
    <tr className="callExpiry"><th colSpan={10} scope="rowgroup"><span>{expiration}　{group[0].dte} 天 DTE　·　{group.length} 張</span></th></tr>
    {group.map(row=><tr key={row.id}><th scope="row">{formatCurrency(row.strike)}</th><td>{percent(row.otmPct)}</td><td>{row.delta===null?dash:row.delta.toFixed(2)}</td><td>{percent(row.iv,0)}</td>
     <td>{row.bid===null?'無買價':formatCurrency(row.bid)} / {row.ask===null?dash:formatCurrency(row.ask)}</td><td>{percent(row.spreadPct)}</td><td>{row.premium===null?dash:formatCurrency(row.premium,0)}</td><td>{percent(row.annualizedPct)}</td>
     <td>{formatNumber(row.openInterest,0)}</td><td>{formatNumber(row.volume,0)}</td></tr>)}
   </Fragment>;})}</tbody></table></div>}
 </section>;
}
