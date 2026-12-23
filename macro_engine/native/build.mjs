import { execFileSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { mkdir, readdir, copyFile, writeFile, readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';

const source = path.dirname(fileURLToPath(import.meta.url));
const build = path.join(source, 'build');
const assets = path.resolve(source, '../../tools/macros');
const sdk = process.env.ANDROID_HOME || process.env.ANDROID_SDK_ROOT;
if (!sdk) throw new Error('Set ANDROID_HOME to an Android SDK with platforms and build-tools.');
const newest = names => names.sort((left, right) => left.localeCompare(right, undefined, { numeric: true })).at(-1);
const tools = path.join(sdk, 'build-tools', newest((await readdir(path.join(sdk, 'build-tools'))).filter(name => /^\d+(\.\d+)*$/.test(name))));
const android = path.join(sdk, 'platforms', newest((await readdir(path.join(sdk, 'platforms'))).filter(name => /^android-\d+$/.test(name))), 'android.jar');
const java = name => process.env.JAVA_HOME ? path.join(process.env.JAVA_HOME, 'bin', name + (process.platform === 'win32' ? '.exe' : '')) : name;
const tool = name => path.join(tools, name + (process.platform === 'win32' ? '.exe' : ''));
const run = (command, args, cwd = source) => execFileSync(command, args, { cwd, stdio: 'inherit', windowsHide: true });
const key = path.join(build, 'android-tools.keystore');
await mkdir(build, { recursive: true });
if (!existsSync(key)) run(java('keytool'), ['-genkeypair', '-keystore', key, '-storepass', 'android', '-keypass', 'android', '-alias', 'androidtools', '-keyalg', 'RSA', '-keysize', '2048', '-validity', '3650', '-dname', 'CN=Android Tools Helpers']);

async function compile(name, files) {
  const directory = path.join(build, name);
  const classes = path.join(directory, 'classes');
  const dex = path.join(directory, 'dex');
  await mkdir(classes, { recursive: true });
  await mkdir(dex, { recursive: true });
  const boot = [android, path.join(tools, 'core-lambda-stubs.jar')].filter(existsSync).join(path.delimiter);
  run(java('javac'), ['-encoding', 'UTF-8', '-source', '8', '-target', '8', '-bootclasspath', boot, '-d', classes, ...files]);
  run(java('jar'), ['cf', path.join(directory, 'classes.jar'), '-C', classes, '.']);
  run(java('java'), ['-cp', path.join(tools, 'lib/d8.jar'), 'com.android.tools.r8.D8', '--min-api', '26', '--lib', android, '--output', dex, path.join(directory, 'classes.jar')]);
  return { directory, dex };
}

async function apk(name, directory, files, resources) {
  const compiled = await compile(name, files);
  const unsigned = path.join(compiled.directory, 'unsigned.apk');
  run(tool('aapt'), ['package', '-f', '-M', path.join(directory, 'AndroidManifest.xml'), ...(resources ? ['-S', path.join(directory, 'res')] : []), '-I', android, '-F', unsigned]);
  run(tool('aapt'), ['add', unsigned, 'classes.dex'], compiled.dex);
  const aligned = path.join(compiled.directory, 'aligned.apk');
  run(tool('zipalign'), ['-f', '4', unsigned, aligned]);
  const output = path.join(compiled.directory, `${name}.apk`);
  run(java('java'), ['-jar', path.join(tools, 'lib/apksigner.jar'), 'sign', '--ks', key, '--ks-pass', 'pass:android', '--key-pass', 'pass:android', '--out', output, aligned]);
  run(java('java'), ['-jar', path.join(tools, 'lib/apksigner.jar'), 'verify', output]);
  return output;
}

const verifierOnly = process.argv.includes('--verifier-only');
if (!verifierOnly) {
  const keyboard = path.join(source, 'keyboard');
  await copyFile(await apk('keyboard', keyboard, ['RecorderKeyboard.java', 'BridgeProvider.java'].map(name => path.join(keyboard, 'src/local/androidtools/recorder', name)), true), path.join(assets, 'recorder-keyboard.apk'));
  const framework = await compile('framework', [path.join(source, 'framework/TouchReplay.java')]);
  run(java('jar'), ['cf', path.join(assets, 'touch-framework.jar'), '-C', framework.dex, 'classes.dex']);
}
if (verifierOnly || process.argv.includes('--verifier')) {
  const verifier = path.resolve(source, '../tests/android/macroverify');
  console.log(`Verifier: ${await apk('verifier', verifier, [path.join(verifier, 'VerifyActivity.java')], false)}`);
}
if (process.argv.includes('--fixture')) {
  if (!process.env.ZIG) throw new Error('Set ZIG to a Zig executable to build the opt-in live test fixture.');
  const fixture = path.resolve(source, '../tests/android/touch-fixture.c');
  const targets = { 'arm64-v8a': 'aarch64-linux-musl', 'armeabi-v7a': 'arm-linux-musleabihf', x86: 'x86-linux-musl', x86_64: 'x86_64-linux-musl' };
  for (const [abi, target] of Object.entries(targets)) {
    const directory = path.join(build, 'fixture', abi);
    await mkdir(directory, { recursive: true });
    run(process.env.ZIG, ['cc', '-target', target, '-static', '-Os', '-s', '-Wall', '-Wextra', '-Werror', fixture, '-o', path.join(directory, 'touch-fixture')]);
  }
}
if (!verifierOnly) {
  const manifestFile = path.resolve(source, '../assets.json');
  const manifest = JSON.parse(await readFile(manifestFile, 'utf8'));
  manifest.source = 'upstream touch binaries; macro_engine/native keyboard and framework';
  manifest.builtAt = new Date().toISOString();
  for (const name of ['recorder-keyboard.apk', 'touch-framework.jar']) {
    const entry = { path: name, sha256: createHash('sha256').update(await readFile(path.join(assets, name))).digest('hex') };
    const index = manifest.files.findIndex(file => file.path === name);
    if (index < 0) manifest.files.push(entry); else manifest.files[index] = entry;
  }
  await writeFile(manifestFile, `${JSON.stringify(manifest, null, 2)}\n`);
}
console.log(verifierOnly ? 'Built offline verifier. Phone not changed.' : 'Built standalone Android Tools helpers. Phone not changed.');
