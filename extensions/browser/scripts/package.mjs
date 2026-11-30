import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, unlinkSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';

const root = resolve(import.meta.dirname, '..');
const dist = resolve(root, 'dist');
const outDir = resolve(root, 'dist-release');

if (!existsSync(resolve(dist, 'manifest.json'))) {
  throw new Error('dist/manifest.json missing — run `npm run build` first');
}

const manifest = JSON.parse(readFileSync(resolve(dist, 'manifest.json'), 'utf8'));
const version = String(manifest.version || '0.4.0');
const zipName = `read-for-agent-mv3-v${version}.zip`;
const zipPath = resolve(outDir, zipName);
const shaPath = `${zipPath}.sha256`;

mkdirSync(outDir, { recursive: true });
if (existsSync(zipPath)) {
  unlinkSync(zipPath);
}

execFileSync('zip', ['-r', '-q', '-X', zipPath, '.'], { cwd: dist, stdio: 'inherit' });

const digest = createHash('sha256').update(readFileSync(zipPath)).digest('hex');
writeFileSync(shaPath, `${digest}  ${zipName}\n`, 'utf8');

console.log(`Packaged ${zipName} (sha256: ${digest.slice(0, 16)}...) into dist-release/`);
