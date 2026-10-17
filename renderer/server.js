'use strict';
// Minimal HTTP wrapper around mmdc. Reads/writes only inside DATA_DIR (shared volume).
// POST /render {"input":"rel/path.mmd","output":"rel/path.png|.svg"} -> {ok:true} | 422 {ok:false,error}
// PNG is capped at MAX_PNG_WIDTH x MAX_PNG_HEIGHT (Telegram mangles huge images): re-rendered with a smaller scale.
const http = require('http');
const fs = require('fs');
const path = require('path');
const { execFile } = require('child_process');

const DATA = path.resolve(process.env.DATA_DIR || '/data');
const MMDC = process.env.MMDC || '/home/mermaidcli/node_modules/.bin/mmdc';
const PUPPETEER_CFG = process.env.PUPPETEER_CONFIG || '/puppeteer-config.json';
// Mermaid layout config: no 800 px window (useMaxWidth false), so wide diagrams keep their natural size.
const MERMAID_CFG = process.env.MERMAID_CONFIG || '/mermaid-config.json';
const TIMEOUT_MS = parseInt(process.env.RENDER_TIMEOUT_MS || '60000', 10);
const MAX_W = parseInt(process.env.MAX_PNG_WIDTH || '2400', 10);
const MAX_H = parseInt(process.env.MAX_PNG_HEIGHT || '4800', 10);
const PORT = parseInt(process.env.PORT || '8081', 10);

function inside(rel, exts) {
  if (typeof rel !== 'string' || !rel) throw new Error('path must be a non-empty string');
  const abs = path.resolve(DATA, rel);
  if (!abs.startsWith(DATA + path.sep)) throw new Error('path escapes data dir');
  if (!exts.includes(path.extname(abs))) throw new Error('expected a ' + exts.join(' or ') + ' file');
  return abs;
}

// IHDR holds width and height of a PNG at bytes 16..24.
function pngSize(file) {
  const b = fs.readFileSync(file);
  return { w: b.readUInt32BE(16), h: b.readUInt32BE(20) };
}

function cleanError(text) {
  return text
    .split('\n')
    .filter((l) => !/^\s*at /.test(l) && !l.includes('mermaid-cli-intercept.invalid') && !l.includes('Generating single mermaid chart'))
    .join('\n')
    .trim()
    .slice(0, 2000);
}

// Chromium is heavy: render strictly one diagram at a time.
let chain = Promise.resolve();
function enqueue(fn) {
  const run = chain.then(fn);
  chain = run.catch(() => {});
  return run;
}

function mmdc(input, output, scale) {
  return new Promise((resolve) => {
    const args = ['-i', input, '-o', output, '-b', 'white', '-s', String(scale), '-c', MERMAID_CFG, '-p', PUPPETEER_CFG];
    execFile(MMDC, args, { timeout: TIMEOUT_MS, maxBuffer: 10 * 1024 * 1024 }, (err, stdout, stderr) => {
      if (err) {
        const msg = cleanError((stderr || '') + '\n' + (err.killed ? 'render timed out' : '')) || String(err.message);
        return resolve({ ok: false, error: msg });
      }
      if (!fs.existsSync(output)) return resolve({ ok: false, error: 'mmdc produced no output file' });
      resolve({ ok: true });
    });
  });
}

async function render(input, output) {
  const res = await mmdc(input, output, 2);
  if (!res.ok || path.extname(output) !== '.png') return res;
  const { w, h } = pngSize(output);
  const factor = Math.min(1, MAX_W / w, MAX_H / h);
  if (factor < 1) return mmdc(input, output, Math.max(0.25, +(2 * factor * 0.99).toFixed(3)));
  return res;
}

function send(res, status, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(status, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) });
  res.end(body);
}

function readBody(req, limit = 65536) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on('data', (c) => {
      size += c.length;
      if (size > limit) { reject(new Error('body too large')); req.destroy(); return; }
      chunks.push(c);
    });
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

const server = http.createServer(async (req, res) => {
  try {
    if (req.method === 'GET' && req.url === '/health') return send(res, 200, { ok: true });
    if (req.method === 'POST' && req.url === '/render') {
      let payload;
      try { payload = JSON.parse(await readBody(req)); } catch (e) { return send(res, 400, { ok: false, error: 'invalid JSON body' }); }
      let input, output;
      try {
        input = inside(payload.input, ['.mmd']);
        output = inside(payload.output, ['.png', '.svg']);
      } catch (e) { return send(res, 400, { ok: false, error: e.message }); }
      if (!fs.existsSync(input)) return send(res, 400, { ok: false, error: 'input file not found' });
      const result = await enqueue(() => render(input, output));
      return send(res, result.ok ? 200 : 422, result);
    }
    send(res, 404, { ok: false, error: 'not found' });
  } catch (e) {
    send(res, 500, { ok: false, error: String(e && e.message || e) });
  }
});

server.listen(PORT, '0.0.0.0', () => console.log('renderer listening on ' + PORT + ', data=' + DATA));
