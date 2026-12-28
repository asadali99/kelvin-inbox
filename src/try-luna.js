import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import http from 'node:http';
import { triage } from './triage.js';
import { model, prepareTrial, askLuna, compare } from './luna.js';

const file = (path) => new URL('../' + path, import.meta.url);
const sample = JSON.parse(readFileSync(file('data/client-inbox.json'), 'utf8'));
const trial = prepareTrial(triage(sample));
try {
  // Network secrets require the cloud environment's HTTPS proxy.
  if (process.env.HTTPS_PROXY || process.env.https_proxy) {
    if (!http.setGlobalProxyFromEnv) throw Error('Use Node 24.14+ for the proxied Luna trial.');
    http.setGlobalProxyFromEnv();
  }
  const { labels, usage } = await askLuna(trial.input, process.env.OPENAI_API_KEY);
  const results = compare(trial, labels);
  const report = { model, source: 'OpenAI Responses API', usage, results };
  mkdirSync(file('output'), { recursive: true });
  writeFileSync(file('output/luna-live.json'), JSON.stringify(report, null, 2) + '\n');
  console.table(results.map(({ messages, label }) => ({ messages: messages.join(', '), label })));
  if (usage) console.log('Tokens used', usage);
  console.log('Saved output/luna-live.json. The review queue is unchanged.');
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
