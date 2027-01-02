import { defineConfig, type Connect } from "vite";
import react from "@vitejs/plugin-react";
import fs from "node:fs";
import {spawn} from "node:child_process";
import type {IncomingMessage, ServerResponse} from "node:http";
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

/** Written by hand on the computer that hosts the private site; Git ignores it. */
interface PrivateWeb {port: number; hosts: string[]; clients: string[]}
const privateWebFile = 'data/private/web.json';
const privateWeb: PrivateWeb = fs.existsSync(privateWebFile)
  ? JSON.parse(fs.readFileSync(privateWebFile, 'utf8')) : {port: 8790, hosts: [], clients: []};

/** Loopback requests pass. Requests forwarded by Tailscale pass only for a listed host and a listed device. */
function allowed(req: IncomingMessage) {
  const host = req.headers.host ?? '', origin = req.headers.origin;
  const forwarded = req.headers['x-forwarded-for'];
  const loopback = /^(127\.0\.0\.1|localhost)(:\d+)?$/.test(host);
  const viaProxy = forwarded !== undefined || Object.keys(req.headers).some(name => name.startsWith('tailscale-'));
  if(viaProxy ? !(privateWeb.hosts.includes(host) && privateWeb.clients.includes(String(forwarded))) : !loopback) return false;
  return !origin || origin === `${viaProxy ? 'https' : 'http'}://${host}`;
}

function privateHandlers(middlewares: Connect.Server) {
  const reply = (res: ServerResponse, status: number, body: string) => {
    res.statusCode = status; res.setHeader('Content-Type', 'application/json'); res.setHeader('Cache-Control', 'no-store'); res.end(body);
  };
  // Covers the pages too: the full local option data is inside the private build.
  middlewares.use((req, res, next) => allowed(req) ? next() : reply(res, 403, '{"error":"forbidden"}'));
  middlewares.use('/api/private-ledger', (_req, res) => {
    const file = path.resolve('data/private/ledger.local.json');
    if(!fs.existsSync(file)) return reply(res, 404, '{"error":"not found"}');
    reply(res, 200, fs.readFileSync(file, 'utf8'));
  });
  middlewares.use('/api/paper', (req, res) => {
    const action = (req.url ?? '').split('?')[0].replace(/^\//, '') || 'view';
    const write = action !== 'view';
    if(!['view', 'approve', 'reject', 'cancel', 'settings'].includes(action)) return reply(res, 404, '{"error":"not found"}');
    // Requiring JSON and the same origin keeps other websites from submitting a decision.
    if(write && (req.method !== 'POST' || !req.headers.origin || !String(req.headers['content-type']).startsWith('application/json'))) return reply(res, 403, '{"error":"forbidden"}');
    let input = '';
    req.on('data', chunk => {input += chunk; if(input.length > 10_000) req.destroy();});
    req.on('end', () => {
      const child = spawn(process.execPath, ['scripts/run-opend-python.mjs', 'scripts/paper_trading.py', action, '--json', write ? input || '{}' : '{}']);
      let out = '', err = '';
      child.stdout.on('data', d => {out += d;}); child.stderr.on('data', d => {err += d;});
      child.on('error', e => reply(res, 500, JSON.stringify({error: e.message})));
      child.on('close', code => {
        const last = (text: string) => text.trim().split('\n').at(-1) ?? '';
        if(code === 0) reply(res, 200, last(out)); else reply(res, 422, JSON.stringify({error: last(err) || '執行失敗'}));
      });
    });
  });
}

// PRIVATE_SITE=1 builds the site for this computer, with the full local data and the paper-trading page.
const privateBuild = process.env.PRIVATE_SITE === '1';

export default defineConfig(({command}) => ({
  base: "./",
  define: {__PRIVATE_SITE__: JSON.stringify(command === 'serve' || privateBuild)},
  server: {host: "127.0.0.1"},
  preview: {host: "127.0.0.1", port: privateWeb.port, strictPort: true, allowedHosts: privateWeb.hosts.map(host => host.split(':')[0])},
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
      const file = path.resolve((command === 'serve' || privateBuild) && fs.existsSync(source.local) ? source.local : source.published);
      this.addWatchFile(file);
      const data = await readData(file);
      return Array.isArray(data) ? packRows(data) : `export default ${asModule(JSON.stringify(data))};`;
    },
  }, {
    name: "private-site",
    // Both the development server and the private site (npm run private:serve) use these handlers.
    configureServer(server) { privateHandlers(server.middlewares); },
    configurePreviewServer(server) { privateHandlers(server.middlewares); },
  }],
}));
