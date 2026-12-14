import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import os from 'node:os';
import { mkdtemp, rm, readdir, readFile } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { safeError } from '../worker.mjs';

async function fixture(testContext) {
  const root = await mkdtemp(path.join(os.tmpdir(), 'android-macro-worker-'));
  const moduleUrl = new URL('../worker.mjs', import.meta.url).href;
  const code = `import { runWorker } from ${JSON.stringify(moduleUrl)}; await runWorker({root: process.argv[1]});`;
  const child = spawn(process.execPath, ['--input-type=module', '-e', code, root], { windowsHide: true,
    stdio: ['pipe', 'pipe', 'pipe'] });
  const events = []; let diagnostics = '';
  const lines = createInterface({ input: child.stdout, crlfDelay: Infinity });
  lines.on('line', line => events.push(JSON.parse(line)));
  child.stderr.on('data', chunk => { diagnostics += chunk; });
  const exited = new Promise(resolve => child.once('close', resolve));
  const wait = async predicate => {
    const deadline = Date.now() + 5000;
    while (!events.some(predicate) && Date.now() < deadline && child.exitCode === null) await delay(10);
    const event = events.find(predicate); assert.ok(event, JSON.stringify({ events, diagnostics })); return event;
  };
  const send = (action, values = {}, id = action) => child.stdin.write(`${JSON.stringify({ id, action, ...values })}\n`);
  testContext.after(async () => {
    if (child.exitCode === null) { child.stdin.end(); await Promise.race([exited, delay(5000, undefined, { ref: false })]); }
    if (child.exitCode === null) { child.kill(); await exited; }
    lines.close();
    assert.equal(path.dirname(root), path.resolve(os.tmpdir()));
    assert.ok(path.basename(root).startsWith('android-macro-worker-'));
    await rm(root, { recursive: true, force: true });
  });
  await wait(event => event.type === 'ready');
  return { child, events, root, send, wait, exited };
}

test('JSON-lines handshake, matching request IDs, invalid commands and orderly shutdown', async testContext => {
  const { child, root, events, send, wait, exited } = await fixture(testContext);
  child.stdin.write('not json\n');
  assert.equal((await wait(event => event.type === 'result' && event.id === null)).ok, false);
  send('unknown', {}, 'unknown-id');
  assert.equal((await wait(event => event.id === 'unknown-id')).ok, false);
  send('list', {}, 'library-id');
  assert.equal((await wait(event => event.id === 'library-id')).ok, true);
  assert.ok(events.some(event => event.type === 'library' && event.macros.length === 0));
  send('shutdown'); assert.equal((await wait(event => event.id === 'shutdown')).ok, true);
  assert.equal(await exited, 0);
  assert.ok(!(await readdir(root)).includes('worker.lock'));
});

test('queued setup is canceled by Stop before any device commands execute', async testContext => {
  const { child, wait } = await fixture(testContext);
  child.stdin.write(`${JSON.stringify({ id: 'setup-id', action: 'setup' })}\n${JSON.stringify({ id: 'stop-id', action: 'stop' })}\n`);
  const result = await wait(event => event.id === 'setup-id');
  assert.equal(result.ok, false);
  assert.match(result.message, /canceled before execution/);
  assert.equal((await wait(event => event.id === 'stop-id')).ok, true);
});

test('stdin EOF releases worker lock without device commands', async testContext => {
  const { child, root, exited } = await fixture(testContext);
  child.stdin.end(); assert.equal(await exited, 0);
  assert.ok(!(await readdir(root)).includes('worker.lock'));
});

test('oversized protocol input returns error and subsequent requests still work', async testContext => {
  const { child, send, wait } = await fixture(testContext);
  child.stdin.write(`${'x'.repeat(1024 * 1024 + 1)}\n`);
  assert.equal((await wait(event => event.type === 'result' && event.id === null)).ok, false);
  send('list'); assert.equal((await wait(event => event.id === 'list')).ok, true);
});

test('second worker reports lock conflict without taking ownership', async testContext => {
  const { root, child } = await fixture(testContext);
  const moduleUrl = new URL('../worker.mjs', import.meta.url).href;
  const second = spawn(process.execPath, ['--input-type=module', '-e',
    `import {runWorker} from ${JSON.stringify(moduleUrl)}; await runWorker({root:process.argv[1]});`, root],
  { windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  let output = ''; second.stdout.on('data', chunk => { output += chunk; }); second.stderr.resume();
  assert.equal(await new Promise(resolve => second.once('close', resolve)), 1);
  const event = JSON.parse(output.trim()); assert.equal(event.type, 'fatal');
  assert.match(event.message, /Another macro worker/);
  assert.equal(JSON.parse(await readFile(path.join(root, 'worker.lock'), 'utf8')).pid, child.pid);
});

test('phone and JSON diagnostic errors never disclose private payloads', () => {
  assert.doesNotMatch(safeError(new Error('ADB command failed: content call secret-text'), 'play'), /secret-text/);
  assert.doesNotMatch(safeError(new Error('ADB command failed: content call secret-text'), 'setup'), /secret-text/);
  assert.doesNotMatch(safeError(new SyntaxError('Unexpected token at private-text'), 'import'), /private-text/);
  assert.match(safeError(new Error('Touchscreen access denied.'), 'begin'), /access denied/);
});
