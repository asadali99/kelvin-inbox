import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { createServer } from 'node:http';
import { triage } from './triage.js';

const file = (path) => new URL('../' + path, import.meta.url);
const data = JSON.parse(readFileSync(file('data/client-inbox.json'), 'utf8'));
const report = triage(data);
const output = JSON.stringify(report, null, 2) + '\n';
mkdirSync(file('output'), { recursive: true });
writeFileSync(file('output/queue.json'), output);
console.log(`${report.messageCount} messages → ${report.cases.length} cases · output/queue.json`);
console.table(
  report.cases.map((c) => ({
    messages: c.messages.map((m) => m.id).join(', '),
    route: c.route,
    topic: c.topic,
    owner: c.owner,
  })),
);

if (process.argv.includes('--serve')) {
  const files = new Map([
    ['/', ['web/index.html', 'text/html']],
    ['/app.js', ['web/app.js', 'text/javascript']],
    ['/style.css', ['web/style.css', 'text/css']],
    ['/queue.json', ['output/queue.json', 'application/json']],
  ]);
  const port = Number(process.env.PORT || 4173);
  createServer((req, res) => {
    const asset = files.get(req.url);
    if (!asset || req.method !== 'GET') return res.writeHead(404).end();
    res.writeHead(200, {
      'Content-Type': asset[1] + '; charset=utf-8',
      'Cache-Control': 'no-store',
      'Content-Security-Policy':
        "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    });
    res.end(readFileSync(file(asset[0])));
  }).listen(port, '127.0.0.1', () => console.log('Open http://127.0.0.1:' + port));
}
