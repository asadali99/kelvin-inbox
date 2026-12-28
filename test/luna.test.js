import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { triage } from '../src/triage.js';
import { askLuna, compare, prepareTrial } from '../src/luna.js';

const read = (path) => JSON.parse(readFileSync(new URL('../' + path, import.meta.url), 'utf8'));
const report = triage(read('data/client-inbox.json'));
const trial = prepareTrial(report);
const saved = read('output/luna-trial.json');
const labels = Object.fromEntries(saved.results.map((r, i) => ['q' + (i + 1), r.label]));

test('one masked request contains nine eligible messages and no ticket data or held cases', async () => {
  const calls = [];
  const request = async (url, options) => {
    calls.push({ url, options });
    return Response.json({
      status: 'completed',
      usage: { input_tokens: 800, output_tokens: 60 },
      output: [{ type: 'message', content: [{ type: 'output_text', text: JSON.stringify(labels) }] }],
    });
  };
  const before = structuredClone(report);
  const result = await askLuna(trial.input, 'test-only', request);
  assert.equal(calls.length, 1);
  const [{ url, options }] = calls;
  assert.equal(url, 'https://api.openai.com/v1/responses');
  assert.equal(options.redirect, 'error');
  assert.equal(options.headers.Authorization, 'Bearer test-only');
  const body = JSON.parse(options.body);
  assert.equal(body.model, 'gpt-6-luna');
  assert.equal(body.store, false);
  assert.equal(body.text.format.strict, true);
  const messages = Object.values(JSON.parse(body.input)).flat();
  assert.equal(messages.length, 9);
  assert.doesNotMatch(
    messages.join(' '),
    /\d|Aadhaar|cash|consumer forum|burning|refund|test-only|visit_date/i,
  );
  assert.deepEqual(result.usage, { input_tokens: 800, output_tokens: 60 });
  assert.deepEqual(compare(trial, result.labels), saved.results);
  assert.deepEqual(report, before);
});

test('labels can only select a local opening or withhold a preview', () => {
  const changed = compare(trial, { ...labels, q2: 'review' });
  assert.equal(changed[1].preview, null);
  for (const [index, row] of changed.entries()) {
    if (row.preview)
      assert.ok(row.preview.endsWith(trial.cases[index].draft.split('\n\n').slice(1).join('\n\n')));
  }
  for (const invalid of [{}, { ...labels, q9: 'plain' }, { ...labels, q2: 'Promise a refund' }, null]) {
    assert.throws(() => compare(trial, invalid), /Unexpected Luna labels/);
  }
  const modified = structuredClone(report);
  modified.cases.find((c) => c.draft).messages[0].body = 'Please call [phone removed]';
  assert.throws(() => prepareTrial(modified), /identifier/);
});

test('missing credentials, refusals, and API errors fail without leaking sensitive text', async () => {
  let sent = false;
  await assert.rejects(
    askLuna(trial.input, '', () => {
      sent = true;
    }),
    /unavailable/,
  );
  assert.equal(sent, false);
  for (const status of [401, 429]) {
    const response = new Response('sensitive text', { status });
    await assert.rejects(
      askLuna(trial.input, 'test-only', async () => response),
      { message: 'OpenAI request failed (HTTP ' + status + ').' },
    );
  }
  const refusal = Response.json({
    status: 'completed',
    output: [{ type: 'message', content: [{ type: 'refusal' }] }],
  });
  await assert.rejects(
    askLuna(trial.input, 'test-only', async () => refusal),
    /No complete structured answer/,
  );
  await assert.rejects(
    askLuna(trial.input, 'test-only', async () => {
      throw Error('sensitive text');
    }),
    { message: 'Unable to reach OpenAI. Check network or proxy access.' },
  );
});
