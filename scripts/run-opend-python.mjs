import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
const python=process.env.OPEND_PYTHON || (process.platform==='darwin' ? '/Library/Developer/CommandLineTools/usr/bin/python3' : 'python3');
const scripts=fileURLToPath(new URL('./',import.meta.url));
const result=spawnSync(python,process.argv.slice(2),{stdio:'inherit',env:{...process.env,PYTHONPATH:[scripts,process.env.PYTHONPATH].filter(Boolean).join(process.platform==='win32'?';':':')}});
if(result.error) console.error(result.error.message);
process.exit(result.status ?? 1);
