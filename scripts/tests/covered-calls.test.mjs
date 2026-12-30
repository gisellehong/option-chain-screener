import test from 'node:test';
import assert from 'node:assert/strict';
import {coveredCallRows, DEFAULT_CALL_FILTERS, filterCalls, snapshotIsStale} from '../../src/lib/coveredCalls.ts';
const base={id:'c',ticker:'SOXL',optionType:'call',expiration:'2027-01-15',dte:16,strike:44,underlyingPrice:40,bid:1,ask:1.1,delta:0.3,iv:120,openInterest:5,volume:2};
test('premium and yield use the Bid against the share price',()=>{
 const [row]=coveredCallRows([base],'SOXL');
 assert.equal(row.premium,100);assert.ok(Math.abs(row.otmPct-10)<1e-9);assert.ok(Math.abs(row.annualizedPct-1/40*365/16*100)<1e-9);
});
test('missing or zero bids and same-day expiry never produce a yield',()=>{
 for(const patch of [{bid:0},{bid:undefined},{bid:NaN}]){const [row]=coveredCallRows([{...base,...patch}],'SOXL');assert.equal(row.bid,null);assert.equal(row.premium,null);assert.equal(row.annualizedPct,null);assert.equal(row.spreadPct,null);}
 assert.equal(coveredCallRows([{...base,dte:0}],'SOXL')[0].annualizedPct,null);
});
test('only calls of the chosen ticker are listed, by expiration then strike',()=>{
 const rows=coveredCallRows([{...base,id:'b',strike:46},base,{...base,id:'a',expiration:'2027-01-08'},{...base,optionType:'put'},{...base,ticker:'AMD'}],'SOXL');
 assert.deepEqual(rows.map(r=>r.id),['a','c','b']);
});
test('default filters keep 7-45 DTE, Delta 0.10-0.35, out of the money',()=>{
 const keep=patch=>filterCalls(coveredCallRows([{...base,...patch}],'SOXL'),DEFAULT_CALL_FILTERS).length;
 assert.equal(keep({}),1);
 for(const patch of [{dte:6},{dte:46},{delta:0.09},{delta:0.36},{delta:0},{strike:39}])assert.equal(keep(patch),0,JSON.stringify(patch));
});
test('a snapshot is stale only when a newer one was due',()=>{
 const at=text=>new Date(text);
 assert.equal(snapshotIsStale(null),true);
 assert.equal(snapshotIsStale('2026-12-30T11:00:00-05:00',at('2026-12-30T11:40:00-05:00')),false);
 assert.equal(snapshotIsStale('2026-12-30T09:15:00-05:00',at('2026-12-30T12:00:00-05:00')),true);
 // After the close, overnight and over the weekend the last run of the day is still current.
 assert.equal(snapshotIsStale('2027-01-08T16:06:00-05:00',at('2027-01-10T12:00:00-05:00')),false);
 assert.equal(snapshotIsStale('2027-01-07T16:06:00-05:00',at('2027-01-10T12:00:00-05:00')),true);
});
