import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import {spawnSync} from 'node:child_process';
import {readData,writeDataSync,readDataSync,sourceDigest} from '../opend-storage.mjs';
import {freezeSnapshot} from '../compare-laok.mjs';

test('Node Parquet reads preserve metadata, sparse fields, nested data and signed zero',async()=>{
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'opend-parquet-'));
 try {
  const file=path.join(root,'data.parquet');
  const payload={candidates:[{id:'a',delta:-0.0,nested:{a:null,b:[1,'1',false]},rawNaN:NaN,rawInfinity:Infinity},{id:'b'}],fresh:true};
  writeDataSync(file,payload);
  assert.deepEqual(await readData(file),payload);
  assert.deepEqual(readDataSync(file),payload);
 }finally{fs.rmSync(root,{recursive:true,force:true});}
});

test('migrated snapshots retain original provenance and frozen decision identity',async()=>{
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'opend-provenance-'));
 try {
  const file=path.join(root,'data/snapshots/2026-10-06/test.json');fs.mkdirSync(path.dirname(file),{recursive:true});
  const payload={generatedAt:'2026-10-06T14:00:00Z',fresh:true,candidates:[{id:'x',ticker:'SOXL',optionType:'put',expiration:'2026-10-09',dte:3,strike:70,underlyingPrice:100,bid:1,ask:1.1,delta:-.05,openInterest:500,volume:100,expiryItmProbability:2,touchProbability:5,soxlFridayBucket:1,iv:100,ivPercentile:80}]};
  const raw=JSON.stringify(payload,null,2)+'\n';fs.writeFileSync(file,raw);
  const frozen=freezeSnapshot(file,root,'2026-10-06T14:00:01Z');
  const original=fs.readFileSync(path.join(root,frozen.decisionFile),'utf8');
  const digest=crypto.createHash('sha256').update(raw).digest('hex');
  const python=process.env.OPEND_PYTHON || (process.platform==='darwin'?'/Library/Developer/CommandLineTools/usr/bin/python3':'python3');
  const result=spawnSync(python,['-c','import sys,json; from opend_storage import write_document; write_document(sys.argv[1],json.load(sys.stdin),source_sha256=sys.argv[2])',file.replace(/\.json$/,'.parquet'),digest],{input:raw,encoding:'utf8',env:{...process.env,PYTHONPATH:path.resolve('scripts')}});
  assert.equal(result.status,0,result.stderr);fs.unlinkSync(file);
  assert.equal(sourceDigest(file),digest);
  assert.deepEqual(await readData(file),payload);
  assert.equal(freezeSnapshot(file,root).decisionFile,frozen.decisionFile);
  assert.equal(fs.readFileSync(path.join(root,frozen.decisionFile),'utf8'),original);
 }finally{fs.rmSync(root,{recursive:true,force:true});}
});
