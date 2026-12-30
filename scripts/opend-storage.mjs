import fs from 'node:fs';
import path from 'node:path';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {asyncBufferFromFile, parquetReadObjects} from 'hyparquet';
import {compressors} from 'hyparquet-compressors';
import JSON5 from 'json5';

const bridge = fileURLToPath(new URL('./opend_storage.py', import.meta.url));
const python = process.env.OPEND_PYTHON || (process.platform === 'darwin' ? '/Library/Developer/CommandLineTools/usr/bin/python3' : 'python3');
export const resolveDataPath = file => !fs.existsSync(file) && file.endsWith('.json') && fs.existsSync(file.replace(/\.json$/, '.parquet')) ? file.replace(/\.json$/, '.parquet') : file;
export const legacyName = name => name.replace(/\.parquet$/, '.json');
const parseStored = text => { try { return JSON.parse(text); } catch { return JSON5.parse(text); } };
export function serializeStored(value) {
  if(typeof value==='number') {
    if(Number.isNaN(value)) return 'NaN';
    if(value===Infinity) return 'Infinity';
    if(value===-Infinity) return '-Infinity';
    if(Object.is(value,-0)) return '-0.0';
  }
  if(Array.isArray(value)) return '['+value.map(serializeStored).join(',')+']';
  if(value && typeof value==='object') return '{'+Object.entries(value).filter(([,v])=>v!==undefined).map(([k,v])=>JSON.stringify(k)+':'+serializeStored(v)).join(',')+'}';
  return JSON.stringify(value);
}
function run(action, file, input) {
  const result=spawnSync(python,[bridge,action,resolveDataPath(file)],{input,encoding:'utf8',maxBuffer:512*1024*1024});
  if(result.status!==0) throw new Error(result.stderr || result.error?.message || `Parquet ${action} failed`);
  return result.stdout;
}
export function readDataSync(file) {
  file=resolveDataPath(file);
  return parseStored(file.endsWith('.parquet') ? run('read',file) : fs.readFileSync(file,'utf8'));
}
export function writeDataSync(file, data) {
  fs.mkdirSync(path.dirname(file),{recursive:true});
  if(file.endsWith('.parquet')) run('write',file,serializeStored(data));
  else fs.writeFileSync(file,JSON.stringify(data,null,2)+'\n');
}
export const sourceDigest = file => run('digest',file).trim();
export async function readData(file) {
  file=resolveDataPath(file);
  if(!file.endsWith('.parquet')) return readDataSync(file);
  const buffer=await asyncBufferFromFile(file);
  const rows=await parquetReadObjects({file:buffer,compressors,columns:['__opend_json']});
  const header=parseStored(rows[0].__opend_json);
  const records=rows.slice(1).map(row=>parseStored(row.__opend_json));
  if(header.shape==='list') return records;
  if(header.shape==='object') return {...header.envelope,[header.listKey]:records};
  return header.value;
}
