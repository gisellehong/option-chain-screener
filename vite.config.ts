import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import fs from "node:fs";
import path from "node:path";
// @ts-ignore Node storage module is shared with the snapshot scripts.
import {readData} from './scripts/opend-storage.mjs';

// The online build only ever reads the filtered files in src/data/published
// (see scripts/publish_scope.py). The local dev server prefers the full local data.
const published = 'src/data/published';
const sources: Record<string, {local: string; published: string}> = {
  'virtual:opend-options': {local: 'src/data/generated/realOptions.parquet', published: `${published}/realOptions.parquet`},
  'virtual:opend-meta': {local: 'src/data/generated/realOptions.meta.parquet', published: `${published}/meta.json`},
  'virtual:tracking': {local: 'src/data/generated/tracking.json', published: `${published}/tracking.json`},
};
// JSON.parse on a string starts faster than a large object literal.
const asModule = (json: string) => `JSON.parse(${JSON.stringify(json)})`;
/** Column names once, values per row: keeps the browser download small. */
function packRows(rows: Record<string, unknown>[]) {
  const keys = [...new Set(rows.flatMap(row => Object.keys(row)))];
  const packed = JSON.stringify([keys, rows.map(row => keys.map(key => row[key]))]);
  return `const [k,r]=${asModule(packed)};export default r.map(v=>{const o={};for(let i=0;i<k.length;i++)if(v[i]!==null)o[k[i]]=v[i];return o;});`;
}

export default defineConfig(({command}) => ({
  base: "./",
  server: {host: "127.0.0.1"},
  build: {
    rollupOptions: {output: {manualChunks(id) {
      // Data changes every run, code rarely: browsers keep the code cached.
      if(id.startsWith('\0virtual:') || /\/data\/.*\.json$/.test(id)) return 'data';
      if(id.includes('node_modules')) return 'vendor';
    }}},
    chunkSizeWarningLimit: 8000,
  },
  plugins: [react(), {
    name: 'opend-parquet',
    resolveId(id) {
      if(id in sources) return '\0' + id;
    },
    async load(id) {
      const source = sources[id.slice(1)];
      if(!id.startsWith('\0') || !source) return;
      const file = path.resolve(command === 'serve' && fs.existsSync(source.local) ? source.local : source.published);
      this.addWatchFile(file);
      const data = await readData(file);
      return Array.isArray(data) ? packRows(data) : `export default ${asModule(JSON.stringify(data))};`;
    },
  }, {
    name: "private-local-ledger",
    // Only the loopback development server reads this file; never bundled into dist.
    configureServer(server) {
      server.middlewares.use('/api/private-ledger', (req, res) => {
        const host=req.headers.host??'';
        const origin=req.headers.origin;
        if(!/^(127\.0\.0\.1|localhost)(:\d+)?$/.test(host) || (origin && origin!==`http://${host}`)) {res.statusCode=403;res.end();return;}
        res.setHeader('Cache-Control','no-store');
        const file=path.resolve('data/private/ledger.local.json');
        if(!fs.existsSync(file)){res.statusCode=404;res.end();return;}
        res.setHeader('Content-Type','application/json');res.end(fs.readFileSync(file));
      });
    },
  }],
}));
