import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createInterface } from 'node:readline';
import { MacroManager } from './manager.js';

const directory = path.dirname(fileURLToPath(import.meta.url));

export function safeError(error, action) {
  if (error instanceof SyntaxError) return 'Invalid JSON recording or metadata. File kept unchanged.';
  if (['begin', 'play', 'setup', 'repair_keyboard', 'restore_keyboard', 'reset', 'stop', 'shutdown'].includes(action) &&
      /ADB command failed|keyboard command|base64|payload|Private|content call/i.test(error.message)) {
    return 'Phone command failed. Check USB connection, input permissions, and keyboard; then Reset Recorder.';
  }
  return String(error.message || 'Macro operation failed.').slice(0, 700);
}

export async function runWorker({ root = path.join(directory, '..', 'macros'),
  assets = path.join(directory, '..', 'tools', 'macros') } = {}) {
  const emit = event => process.stdout.write(`${JSON.stringify(event)}\n`);
  const manager = new MacroManager({ root, assets, emit });
  let queue = Promise.resolve();
  let closing = false;
  let ready = false;
  let cancellationVersion = 0;
  try {
    const [major, minor] = process.versions.node.split('.').map(Number);
    if (major < 22 || (major === 22 && minor < 12)) throw new Error('Macros require Node.js 22.12 or newer.');
    await manager.init(); ready = true;
    emit({ type: 'ready' }); await manager.library();
    const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
    input.on('line', line => {
      let request;
      try {
        if (Buffer.byteLength(line) > 1024 * 1024) throw new Error('Command too large.');
        request = JSON.parse(line);
        if (!request || typeof request.id !== 'string' || typeof request.action !== 'string') throw new Error('Invalid command.');
      } catch { emit({ type: 'result', id: null, ok: false, message: 'Invalid macro command JSON.' }); return; }
      if (closing) return;
      if (['stop', 'reset', 'shutdown'].includes(request.action)) { cancellationVersion++; manager.interrupt(); }
      const version = cancellationVersion;
      if (request.action === 'shutdown') closing = true;
      queue = queue.then(async () => {
        try {
          if (version !== cancellationVersion && ['begin', 'play', 'setup', 'import', 'repair_keyboard'].includes(request.action)) {
            throw new Error('Macro start canceled before execution.');
          }
          await manager.dispatch(request);
          emit({ type: 'result', id: request.id, ok: true, action: request.action });
          if (request.action === 'shutdown') { input.close(); process.stdin.destroy(); }
        } catch (error) {
          emit({ type: 'result', id: request.id, ok: false, action: request.action, message: safeError(error, request.action) });
          if (request.action === 'shutdown') closing = false;
        }
      }).catch(() => { emit({ type: 'fatal', message: 'Macro command processing failed. Restart app and recover recorder.' }); });
    });
    input.once('close', () => {
      closing = true; cancellationVersion++; manager.interrupt();
      queue = queue.then(async () => {
        try { await manager.stop(true); }
        catch { emit({ type: 'log', message: 'Phone cleanup incomplete. Recovery required on next launch.' }); }
        finally { await manager.store.unlock(); }
      });
    });
  } catch (error) {
    if (ready) await manager.store.unlock().catch(() => {});
    emit({ type: 'fatal', message: safeError(error, 'startup') }); process.exitCode = 1;
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) await runWorker();
