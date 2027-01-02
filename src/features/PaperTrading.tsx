import {useCallback, useEffect, useState} from 'react';
import {formatCurrency} from '../lib/format';

interface Leg {type:'put'|'call';side:'short'|'long';strike:number;bid:number;ask:number;delta:number}
interface Trade {
 id:string;ticker:string;sector:string;structure:string;expiration:string;dte:number;legs:Leg[];contracts:number;
 maxLoss?:number;breakevens?:number[];probProfit?:number;ev?:number;shortDeltas?:number[];calledAwayPnl?:number;
}
interface Row extends Trade {creditDollars?:number;expectedMove?:number;fees?:number;reasons:string[];tradable:boolean;decision?:'approved'|'rejected';autopilotNote?:string}
interface Order extends Trade {automatic?:boolean;tradeId:string;limit:number;submittedAt:string}
interface Position extends Trade {tradeId:string;credit:number;mark:number;unrealized:number;markedAt?:string;openedAt:string;issue:string|null}
interface Closed extends Position {closedAt:string;closePrice:number;exitReason:string;pnl:number;worstSidePnl:number}
interface TickerInfo {ticker:string;underlying?:number;iv?:number|null;rv?:number|null;ivRank?:number|null;ivDays?:number;isEtf?:boolean;note?:string|null;
 event?:{earnings?:string;exDividend?:string;exDividendEstimate?:string;dividendKnown?:boolean}}
interface Desk {
 scan:null|{at:string;date:string;marketOpen:boolean;rows:Row[];tickers:TickerInfo[]};orders:Order[];positions:Position[];closed:Closed[];
 history?:{date:string;profit:number}[];updatedAt:string|null;lastError:null|{at:string;message:string};
 settings:{accountSize:number;autopilot?:boolean;holdings:Record<string,{shares:number;averageCost:number;asOf:string;source:string}>};
 rules:Record<string,number>;
 account:{accountSize:number;equity:number;realized:number;unrealized:number;worstSideRealized:number;openRisk:number;riskLimit:number;tradeLimit:number;halted:boolean;submittedToday:number;maxDrawdown:{dollars:number;pct:number};trades:number;wins:number;winRate:null|{rate:number;low:number;high:number}};
}
const NAMES:Record<string,string>={csp:'現金擔保賣 Put CSP',put_spread:'Put credit spread',call_spread:'Call credit spread',iron_condor:'Iron condor',covered_call:'Covered call'};
const EXITS:Record<string,string>={take_profit:'止盈 50%',stop_loss:'停損',time_exit:'到期前 7 天'};
const dash='—';
const money=(n:number|null|undefined,digits=0)=>n===null||n===undefined?dash:formatCurrency(n,digits);
const pct=(n:number|null|undefined,digits=0)=>n===null||n===undefined?dash:`${(n*100).toFixed(digits)}%`;
const when=(iso:string|null|undefined)=>iso?new Intl.DateTimeFormat('zh-TW',{timeZone:'Asia/Singapore',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(new Date(iso)):dash;
const strikes=(t:Trade)=>t.legs.map(l=>`${l.side==='short'?'賣':'買'} ${l.strike} ${l.type==='put'?'P':'C'}`).join(' / ');
const tone=(n:number|null|undefined)=>n===null||n===undefined||n===0?'':n>0?'paperGain':'paperLoss';

function Metric({label,value,detail}:{label:string;value:string;detail:string}){return <div className="metric"><span>{label}</span><strong>{value}</strong><small>{detail}</small></div>;}

export function PaperTrading(){
 const [desk,setDesk]=useState<Desk|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(''),[confirming,setConfirming]=useState('');
 const [showAll,setShowAll]=useState(false),[structure,setStructure]=useState('All'),[ticker,setTicker]=useState('All');
 const call=useCallback(async(action:string,body?:unknown)=>{
  setBusy(action+JSON.stringify(body??''));setError('');
  try{
   const r=await fetch(`/api/paper/${action}`,body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
   const data=await r.json();
   if(!r.ok)throw new Error(data.error||'執行失敗');
   setDesk(data);setConfirming('');
  }catch(e){setError(e instanceof Error?e.message:'執行失敗');}
  setBusy('');
 },[]);
 useEffect(()=>{void call('view');const timer=setInterval(()=>{if(!document.hidden)void call('view');},120_000);return()=>clearInterval(timer);},[call]);
 if(!desk)return <section className="wideWorkspace"><div className="emptyState"><h3>{error?'無法讀取模擬帳戶':'讀取模擬帳戶…'}</h3><p>{error}</p></div></section>;
 const {account,rules,scan}=desk;
 const today=new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York'}).format(new Date());
 const rows=scan?.rows??[],tradable=rows.filter(r=>r.tradable);
 const shown=rows.filter(r=>(showAll||r.tradable)&&(structure==='All'||r.structure===structure)&&(ticker==='All'||r.ticker===ticker));
 const range=account.winRate,auto=desk.settings.autopilot!==false,profit=account.equity-account.accountSize;
 return <section className="wideWorkspace paper">
  <div className="sectionHead"><div><span className="eyebrow">只用行情，不會送出真實委託 · PAPER ONLY</span><h2>模擬交易 · Paper trading</h2>
   <p>掃描 {when(scan?.at)}　·　持倉更新 {when(desk.updatedAt)}（新加坡時間）</p></div><button type="button" disabled={!!busy} onClick={()=>void call('view')}>重新讀取 Refresh</button></div>
  {error&&<p role="alert" className="notice warning">{error}</p>}
  {desk.lastError&&<p role="alert" className="notice warning">上次排程在 {when(desk.lastError.at)} 失敗：{desk.lastError.message}</p>}
  <div className={`paperPilot${auto?' on':''}`}><div><strong>{auto?'自動駕駛開啟 Autopilot on':'自動駕駛關閉 Autopilot off'}</strong>
   <p>{auto?`每個交易日 09:45 ET 後掃描一次，自動送出最佳候選，一天最多 ${rules.maxNewPerDay} 筆，一檔只開一組。今天已送出 ${account.submittedToday} 筆。`:'掃描照常，但新交易要你按核准。已有的持倉仍會自動止盈、停損和到期前平倉。'}</p></div>
   <button type="button" disabled={!!busy} onClick={()=>void call('settings',{autopilot:!auto})}>{auto?'停止開新倉 Stop':'開啟 Turn on'}</button></div>
  {account.halted&&<p role="alert" className="notice warning">帳戶今日虧損達 {rules.dailyLossPct}%，今天停開新倉。</p>}
  <div className="metricGrid">
   <Metric label="總損益 Total P&L" value={money(profit)} detail={`${money(account.accountSize)} → ${money(account.equity)}，含未平倉 ${money(account.unrealized)}`}/>
   <Metric label="已實現 Realized" value={money(account.realized)} detail={`全部以較差一側成交：${money(account.worstSideRealized)}`}/>
   <Metric label="使用中風險 Open risk" value={money(account.openRisk)} detail={`上限 ${money(account.riskLimit)}，單筆 ${money(account.tradeLimit)}`}/>
   <Metric label="勝率 Win rate" value={range?pct(range.rate):dash} detail={range?`95% 區間 ${pct(range.low)}–${pct(range.high)}，${account.trades} 筆`:'還沒有平倉交易'}/>
  </div>

  <h3>損益曲線 P&L curve</h3>
  <Curve points={desk.history??[]} drawdown={account.maxDrawdown}/>

  <h3>候選 Candidates</h3>
  {!scan?<div className="emptyState"><h3>還沒有掃描</h3><p>每個交易日 09:45 ET 後自動掃描。</p></div>:<>
   {(!scan.marketOpen||scan.date!==today)&&<p className="notice warning">{scan.marketOpen?`這是 ${scan.date} 的掃描，今天還不能核准。`:'這次掃描時美股休市，所有列都不可交易，數字只供參考。'}</p>}
   <div className="filterBar">
    <label>策略 Structure<select value={structure} onChange={e=>setStructure(e.target.value)}><option value="All">全部</option>{Object.entries(NAMES).map(([id,name])=><option key={id} value={id}>{name}</option>)}</select></label>
    <label>標的 Ticker<select value={ticker} onChange={e=>setTicker(e.target.value)}><option value="All">全部</option>{scan.tickers.map(t=><option key={t.ticker}>{t.ticker}</option>)}</select></label>
    <button type="button" aria-pressed={showAll} className={showAll?'active':''} onClick={()=>setShowAll(!showAll)}>顯示不可交易 Show not tradable</button>
   </div>
   <p className="sourceLine">可交易 {tradable.length} 列，共 {rows.length} 列；每檔每種策略只列最佳一組。金額都是每口。EV 用 30 天實際波動率計算並扣除來回手續費；P(profit) 用隱含波動率。</p>
   {!shown.length?<div className="emptyState"><h3>沒有通過全部規則的交易</h3><p>按「顯示不可交易」可以看每一列沒通過的原因。</p></div>:
   <div className="tableWrap"><table><thead><tr><th>標的</th><th>策略與履約價</th><th>到期 DTE</th><th>Credit</th><th>Breakeven</th><th>最大虧損</th><th>Delta</th><th>P(profit)</th><th>EV</th><th>口數</th><th>決定</th></tr></thead>
    <tbody>{shown.map(r=><tr key={r.id}><th scope="row">{r.ticker}<small>{r.sector}</small></th>
     <td>{NAMES[r.structure]}<small>{strikes(r)}</small>{r.calledAwayPnl!==undefined&&<small className={tone(r.calledAwayPnl)}>被買走時相對成本 {money(r.calledAwayPnl)}／口</small>}</td>
     <td>{r.expiration.slice(5)}<small>{r.dte} 天</small></td><td>{money(r.creditDollars)}</td><td>{r.breakevens?.map(b=>b.toFixed(2)).join(' / ')??dash}</td><td>{money(r.maxLoss)}</td>
     <td>{r.shortDeltas?.map(d=>d.toFixed(2)).join(' / ')??dash}</td><td>{pct(r.probProfit)}</td><td className={tone(r.ev)}>{money(r.ev,2)}</td><td>{r.contracts}</td>
     <td>{r.decision?(r.decision==='approved'?'已送出':'已略過'):!r.tradable?<><strong>NOT TRADABLE</strong>{r.reasons.map(x=><small key={x}>{x}</small>)}</>:
      auto?<><span>未送出</span>{r.autopilotNote&&<small>{r.autopilotNote}</small>}</>:
      confirming===r.id?<div className="paperActions"><small>確定模擬賣出 {r.contracts} 口？最大虧損 {money((r.maxLoss??0)*r.contracts)}</small><button type="button" className="active" disabled={!!busy} onClick={()=>void call('approve',{id:r.id})}>{busy?'重新檢查報價…':'是，核准 Yes'}</button><button type="button" disabled={!!busy} onClick={()=>setConfirming('')}>取消</button></div>:
      <div className="paperActions"><button type="button" disabled={!!busy||scan.date!==today} onClick={()=>setConfirming(r.id)}>核准 Approve</button><button type="button" disabled={!!busy||scan.date!==today} onClick={()=>void call('reject',{id:r.id})}>略過 Skip</button></div>}</td></tr>)}</tbody></table></div>}
  </>}

  <h3>等待成交 Pending orders</h3>
  {!desk.orders.length?<p className="sourceLine">沒有等待中的模擬委託。</p>:<div className="tableWrap"><table><thead><tr><th>標的</th><th>策略</th><th>到期</th><th>限價 Credit</th><th>口數</th><th>送出</th><th></th></tr></thead>
   <tbody>{desk.orders.map(o=><tr key={o.tradeId}><th scope="row">{o.ticker}</th><td>{NAMES[o.structure]}<small>{strikes(o)}</small></td><td>{o.expiration}</td><td>{money(o.limit,2)}</td><td>{o.contracts}</td><td>{when(o.submittedAt)}<small>{o.automatic?'自動':'手動'}</small></td><td><button type="button" disabled={!!busy} onClick={()=>void call('cancel',{tradeId:o.tradeId})}>取消委託</button></td></tr>)}</tbody></table></div>}

  <h3>持倉 Open positions</h3>
  {!desk.positions.length?<p className="sourceLine">沒有模擬持倉。</p>:<div className="tableWrap"><table><thead><tr><th>標的</th><th>策略</th><th>到期 DTE</th><th>收入</th><th>現在買回</th><th>止盈／停損價</th><th>未實現</th><th>口數</th><th>狀態</th></tr></thead>
   <tbody>{desk.positions.map(p=><tr key={p.tradeId}><th scope="row">{p.ticker}</th><td>{NAMES[p.structure]}<small>{strikes(p)}</small></td><td>{p.expiration}<small>{p.dte} 天</small></td><td>{money(p.credit,2)}</td><td>{money(p.mark,2)}</td><td>{money(p.credit*(1-rules.takeProfitPct/100),2)} / {money(p.credit*(1+rules.stopLossCredits),2)}</td><td className={tone(p.unrealized)}>{money(p.unrealized)}</td><td>{p.contracts}</td><td>{p.issue??`更新 ${when(p.markedAt??p.openedAt)}`}</td></tr>)}</tbody></table></div>}

  <h3>已平倉 Closed trades</h3>
  {!desk.closed.length?<p className="sourceLine">還沒有平倉紀錄。</p>:<div className="tableWrap"><table><thead><tr><th>標的</th><th>策略</th><th>平倉</th><th>原因</th><th>收入 → 買回</th><th>口數</th><th>損益</th><th>較差一側損益</th></tr></thead>
   <tbody>{[...desk.closed].reverse().map(c=><tr key={c.tradeId}><th scope="row">{c.ticker}</th><td>{NAMES[c.structure]}<small>{strikes(c)}</small></td><td>{when(c.closedAt)}</td><td>{EXITS[c.exitReason]??c.exitReason}</td><td>{money(c.credit,2)} → {money(c.closePrice,2)}</td><td>{c.contracts}</td><td className={tone(c.pnl)}>{money(c.pnl)}</td><td className={tone(c.worstSidePnl)}>{money(c.worstSidePnl)}</td></tr>)}</tbody></table></div>}

  {scan&&<details><summary>各標的資料狀態 Data status（{scan.tickers.length} 檔）</summary><div className="tableWrap"><table><thead><tr><th>標的</th><th>股價</th><th>IV / 30 天 RV</th><th>IV rank</th><th>財報</th><th>除息</th><th>備註</th></tr></thead>
   <tbody>{scan.tickers.map(t=><tr key={t.ticker}><th scope="row">{t.ticker}</th><td>{money(t.underlying,2)}</td><td>{pct(t.iv)} / {pct(t.rv)}</td><td>{t.ivRank!==null&&t.ivRank!==undefined?t.ivRank.toFixed(0):`累積 ${t.ivDays??0}/${rules.ivRankMinDays} 天`}</td>
    <td>{t.isEtf?'不適用':t.event?.earnings??'不明'}</td><td>{t.event?.exDividend??(t.event?.exDividendEstimate?`約 ${t.event.exDividendEstimate}`:t.event?.dividendKnown?'不配息':'不明')}</td><td>{t.note??''}</td></tr>)}</tbody></table></div>
   <p className="sourceLine">IV rank 目前只顯示，不用來過濾，因為原 setup 沒有給門檻。</p></details>}
  <Settings desk={desk} busy={!!busy} save={payload=>void call('settings',payload)}/>
 </section>;
}

function Curve({points,drawdown}:{points:{date:string;profit:number}[];drawdown:{dollars:number;pct:number}}){
 if(points.length<2)return <p className="sourceLine">累積兩個交易日後開始畫線，目前 {points.length} 天。</p>;
 const values=points.map(p=>p.profit),low=Math.min(0,...values),high=Math.max(0,...values),span=high-low||1;
 const x=(i:number)=>i/(points.length-1)*100,y=(v:number)=>4+(high-v)/span*92;
 const last=points[points.length-1];
 return <figure className="paperCurve"><div><span>{money(high)}</span><span>{money(low)}</span></div>
  <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label={`每日總損益，${points[0].date} 到 ${last.date}，最新 ${money(last.profit)}`}>
   <line x1="0" x2="100" y1={y(0)} y2={y(0)}/><polyline points={points.map((p,i)=>`${x(i)},${y(p.profit)}`).join(' ')}/></svg>
  <figcaption>{points[0].date} → {last.date}，每日總損益（含未平倉）。最大回撤 {money(-drawdown.dollars)}（{drawdown.pct.toFixed(2)}%）。</figcaption></figure>;
}

function Settings({desk,busy,save}:{desk:Desk;busy:boolean;save:(payload:unknown)=>void}){
 const soxl=desk.settings.holdings.SOXL;
 const [size,setSize]=useState(String(desk.settings.accountSize)),[shares,setShares]=useState(String(soxl?.shares??0)),[cost,setCost]=useState(String(soxl?.averageCost??0));
 return <details><summary>模擬帳戶設定 Settings</summary><div className="filterBar">
  <label>帳戶大小 Account size<input type="number" min={1000} value={size} onChange={e=>setSize(e.target.value)}/></label>
  <label>SOXL 股數 Shares<input type="number" min={0} value={shares} onChange={e=>setShares(e.target.value)}/></label>
  <label>SOXL 平均成本 Average cost<input type="number" min={0} step={0.01} value={cost} onChange={e=>setCost(e.target.value)}/></label>
  <button type="button" disabled={busy||!Number(size)} onClick={()=>save({accountSize:Number(size),...(Number(shares)!==(soxl?.shares??0)||Number(cost)!==(soxl?.averageCost??0)?{holdings:{SOXL:{shares:Number(shares),averageCost:Number(cost)}}}:{})})}>儲存 Save</button></div>
  <p className="sourceLine">{soxl?`持股來源：${soxl.source}，${soxl.asOf}。買賣正股後要在這裡更新。`:'尚未設定持股，不會產生 covered call。'} 模擬損益只計算 covered call 的選擇權腿，不含正股漲跌。</p></details>;
}
