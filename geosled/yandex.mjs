import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const img = process.argv[2];
const outBase = process.argv[3] || path.join(process.cwd(), 'yandex_result');
if (!img || !fs.existsSync(img)) { console.error('usage: node yandex.mjs <image> [outBase]'); process.exit(2); }

const port = 9300 + Math.floor(Math.random() * 300);
const prof = path.join(path.dirname(outBase), 'prof_y_' + Date.now());
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const child = spawn(EDGE, [
  '--headless=new', '--no-sandbox', '--disable-gpu', '--no-first-run', '--hide-scrollbars',
  '--disable-blink-features=AutomationControlled', '--mute-audio',
  `--remote-debugging-port=${port}`, `--user-data-dir=${prof}`,
  '--window-size=1400,2600', 'about:blank'
], { stdio: 'ignore' });

class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
    const c = new CDP(ws);
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && c.pending.has(msg.id)) {
        const { resolve, reject } = c.pending.get(msg.id);
        c.pending.delete(msg.id);
        msg.error ? reject(new Error(JSON.stringify(msg.error))) : resolve(msg.result);
      }
    };
    return c;
  }
  send(method, params = {}) { const id = ++this.id; this.ws.send(JSON.stringify({ id, method, params })); return new Promise((resolve, reject) => this.pending.set(id, { resolve, reject })); }
  close() { try { this.ws.close(); } catch {} }
}

async function main() {
  let page = null;
  for (let i = 0; i < 60; i++) {
    let l = [];
    try { l = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json(); } catch {}
    page = l.find((t) => t.type === 'page' && /^https?:/.test(t.url)) || l.find((t) => t.type === 'page');
    if (page) break;
    await sleep(300);
  }
  const cdp = await CDP.connect(page.webSocketDebuggerUrl);
  await cdp.send('Page.enable'); await cdp.send('Runtime.enable'); await cdp.send('DOM.enable');
  await cdp.send('Page.navigate', { url: 'https://yandex.ru/images/' });
  await sleep(5000);

  await cdp.send('Runtime.evaluate', { expression: `document.querySelector('.HeaderDesktopActions-CbirButton')?.click()` });
  await sleep(2500);

  let href = '';
  for (let attempt = 1; attempt <= 3; attempt++) {
    let nodeId = 0;
    for (let i = 0; i < 20; i++) {
      const doc = await cdp.send('DOM.getDocument', { depth: 3 });
      const q = await cdp.send('DOM.querySelector', { nodeId: doc.root.nodeId, selector: 'input[type=file]' });
      if (q.nodeId) { nodeId = q.nodeId; break; }
      await sleep(400);
    }
    if (!nodeId) throw new Error('file input not found');
    await cdp.send('DOM.setFileInputFiles', { nodeId, files: [img] });
    console.log('file attached (attempt ' + attempt + ')');

    for (let i = 0; i < 15; i++) {
      await sleep(1000);
      const r = await cdp.send('Runtime.evaluate', { expression: 'location.href', returnByValue: true });
      href = r.result?.value || '';
      if (/rpt=imageview/.test(href)) break;
    }
    if (/rpt=imageview/.test(href)) break;

    // panel lost the file (input re-rendered): reopen and retry
    await cdp.send('Runtime.evaluate', { expression: `document.querySelector('.HeaderDesktopActions-CbirButton')?.click()` });
    await sleep(1500);
  }
  for (let i = 0; i < 40; i++) {
    await sleep(1000);
    const t = await cdp.send('Runtime.evaluate', { expression: 'document.body ? document.body.innerText.length : 0', returnByValue: true });
    if ((t.result?.value || 0) > 800) break;
  }
  await sleep(5000);

  const text = await cdp.send('Runtime.evaluate', { expression: 'document.body ? document.body.innerText : ""', returnByValue: true });
  const txt = text.result?.value || '';
  fs.writeFileSync(outBase + '.txt', txt, 'utf8');

  const links = await cdp.send('Runtime.evaluate', {
    returnByValue: true,
    expression: `(() => {
      const out = [];
      for (const a of document.querySelectorAll('a[href^="http"]')) {
        const h = a.href;
        if (/yandex\\.|ya\\.ru|yastatic/.test(h)) continue;
        out.push({ title: (a.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 160), url: h });
      }
      const seen = new Set();
      return out.filter((x) => !seen.has(x.url) && seen.add(x.url)).slice(0, 40);
    })()`
  });
  fs.writeFileSync(outBase + '.json', JSON.stringify(links.result?.value || [], null, 2), 'utf8');

  const metrics = await cdp.send('Page.getLayoutMetrics');
  const size = metrics.cssContentSize || { width: 1400, height: 2600 };
  const h = Math.min(Math.ceil(size.height), 7000);
  const shot = await cdp.send('Page.captureScreenshot', {
    format: 'png', captureBeyondViewport: true,
    clip: { x: 0, y: 0, width: Math.ceil(size.width), height: h, scale: 1 }
  });
  fs.writeFileSync(outBase + '.png', Buffer.from(shot.data, 'base64'));
  console.log(JSON.stringify({ href, png: outBase + '.png', textLen: txt.length }, null, 2));
  cdp.close();
}

main().catch((e) => { console.error('ERR', e.message); process.exitCode = 1; })
  .finally(async () => { try { child.kill(); } catch {} await sleep(800); try { fs.rmSync(prof, { recursive: true, force: true }); } catch {} process.exit(); });
