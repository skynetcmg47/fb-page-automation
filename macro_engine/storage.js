import path from 'node:path';
import { randomUUID } from 'node:crypto';
import { mkdir, open, rename, unlink, readdir, stat } from 'node:fs/promises';
import { validateRecording } from './simulator/events.js';
import { playbackSteps } from './simulator/text.js';

export const MAX_BYTES = 16 * 1024 * 1024;
const identifier = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

export function validName(value) {
  if (typeof value !== 'string' || !value.trim() || value.trim().length > 64 || /[\x00-\x1f]/.test(value)) {
    throw new Error('Macro name must contain 1-64 characters without control characters.');
  }
  return value.trim();
}

export async function readJson(filename, limit = MAX_BYTES) {
  const file = await open(filename, 'r');
  try {
    if ((await file.stat()).size > limit) throw new Error('JSON file exceeds 16 MB limit.');
    const buffer = Buffer.alloc(limit + 1);
    let length = 0;
    while (length < buffer.length) {
      const { bytesRead } = await file.read(buffer, length, buffer.length - length, null);
      if (!bytesRead) break;
      length += bytesRead;
    }
    if (length > limit) throw new Error('JSON file exceeds 16 MB limit.');
    return JSON.parse(buffer.subarray(0, length).toString('utf8'));
  } finally { await file.close(); }
}

export async function atomicJson(filename, value) {
  const temporary = `${filename}.${randomUUID()}.tmp`;
  try {
    const file = await open(temporary, 'wx', 0o600);
    try { await file.writeFile(JSON.stringify(value)); await file.sync(); }
    finally { await file.close(); }
    await rename(temporary, filename);
  } finally { await unlink(temporary).catch(() => {}); }
}

export function summary(entry) {
  const steps = playbackSteps(entry.recording);
  const durationMs = steps.reduce((duration, step) => Math.max(duration, step.startMs + step.durationMs), 0);
  return {
    id: entry.id, name: entry.name, model: entry.model, createdAt: entry.createdAt,
    serial: entry.recording.device.serial,
    width: entry.recording.device.width, height: entry.recording.device.height, durationMs,
    requiresKeyboard: Boolean(entry.recording.textSteps?.length),
    textInputs: (entry.recording.textSteps ?? []).filter(step => step.type === 'text')
      .map(step => ({ name: step.name, value: step.text })),
  };
}

export class MacroStore {
  constructor(root) { this.root = path.resolve(root); }
  async init() { await mkdir(this.root, { recursive: true }); }
  filename(id) {
    if (!identifier.test(id)) throw new Error('Invalid macro ID.');
    return path.join(this.root, `${id}.json`);
  }
  async get(id) {
    const entry = await readJson(this.filename(id), MAX_BYTES + 65536);
    if (entry.id !== id) throw new Error('Macro metadata does not match file.');
    validName(entry.name);
    validateRecording(entry.recording);
    return entry;
  }
  async list() {
    const macros = []; const errors = [];
    for (const filename of await readdir(this.root)) {
      if (!filename.endsWith('.json') || !identifier.test(filename.slice(0, -5))) continue;
      try { macros.push(summary(await this.get(filename.slice(0, -5)))); }
      catch { errors.push(`Cannot load macro ${filename}; file kept unchanged.`); }
    }
    return { macros: macros.sort((left, right) => left.name.localeCompare(right.name)), errors };
  }
  async save(recording, name, model) {
    validateRecording(recording);
    if (Buffer.byteLength(JSON.stringify(recording)) > MAX_BYTES) throw new Error('Recording exceeds 16 MB limit.');
    const entry = { id: randomUUID(), name: validName(name), model, createdAt: new Date().toISOString(), recording };
    await atomicJson(this.filename(entry.id), entry);
    return summary(entry);
  }
  async rename(id, name) {
    const entry = await this.get(id); entry.name = validName(name);
    await atomicJson(this.filename(id), entry); return summary(entry);
  }
  async remove(id) { await unlink(this.filename(id)); }
  async export(id, filename) {
    if (path.resolve(filename).toLowerCase().startsWith(`${this.root.toLowerCase()}${path.sep}`)) {
      throw new Error('Export outside macro library to avoid overwriting library or recovery files.');
    }
    await atomicJson(path.resolve(filename), (await this.get(id)).recording);
  }
  async metadata(name, fallback = null) {
    try { return await readJson(path.join(this.root, name), 65536); }
    catch (error) { if (error.code === 'ENOENT') return fallback; throw error; }
  }
  async setMetadata(name, value) { await atomicJson(path.join(this.root, name), value); }
  async clearMetadata(name) { await unlink(path.join(this.root, name)).catch(error => { if (error.code !== 'ENOENT') throw error; }); }
  async lock() {
    const filename = path.join(this.root, 'worker.lock');
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const file = await open(filename, 'wx', 0o600);
        try { await file.writeFile(JSON.stringify({ pid: process.pid })); }
        finally { await file.close(); }
        this.ownsLock = true; return;
      } catch (error) {
        if (error.code !== 'EEXIST') throw error;
        const { pid } = await readJson(filename, 1024);
        if (!Number.isSafeInteger(pid) || pid < 1) throw new Error('Invalid macro worker lock. Inspect macros/worker.lock.');
        try { process.kill(pid, 0); }
        catch (probe) {
          if (probe.code !== 'ESRCH') throw new Error('Cannot verify existing macro worker.');
          const before = await stat(filename);
          if ((await readJson(filename, 1024)).pid === pid && (await stat(filename)).mtimeMs === before.mtimeMs) {
            await unlink(filename); continue;
          }
        }
        throw new Error('Another macro worker is running. Close other Android Tools windows first.');
      }
    }
    throw new Error('Cannot acquire macro worker lock.');
  }
  async unlock() {
    if (this.ownsLock && (await this.metadata('worker.lock'))?.pid === process.pid) await this.clearMetadata('worker.lock');
    this.ownsLock = false;
  }
}
