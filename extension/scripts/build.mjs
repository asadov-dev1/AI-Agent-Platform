// Builds dist/chrome and dist/firefox from the one shared source tree and
// packages each as a .zip. Dependency-free: manifests are merged (arrays are
// concatenated, objects merged, scalars overridden), icons are generated.
import { deflateRawSync, deflateSync, crc32 } from 'node:zlib';
import { cpSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const TARGETS = ['chrome', 'firefox'];

export function mergeManifest(base, extra) {
  const out = { ...base };
  for (const [k, v] of Object.entries(extra)) {
    if (Array.isArray(v) && Array.isArray(out[k])) out[k] = [...new Set([...out[k], ...v])];
    else if (v && typeof v === 'object' && !Array.isArray(v) && out[k] && typeof out[k] === 'object') out[k] = mergeManifest(out[k], v);
    else out[k] = v;
  }
  return out;
}

function png(size) {
  // Solid rounded square with a white "spark"; no external image tooling.
  const rows = [];
  const c = (size - 1) / 2;
  for (let y = 0; y < size; y += 1) {
    const row = [0];
    for (let x = 0; x < size; x += 1) {
      const dx = Math.abs(x - c), dy = Math.abs(y - c);
      const r = size * 0.42, corner = size * 0.2;
      const inside = dx <= r && dy <= r && !(dx > r - corner && dy > r - corner && Math.hypot(dx - (r - corner), dy - (r - corner)) > corner);
      const spark = Math.abs(dx) + Math.abs(dy) < size * 0.2 || (dx < size * 0.04 && dy < size * 0.3) || (dy < size * 0.04 && dx < size * 0.3);
      row.push(...(inside ? (spark ? [255, 255, 255, 255] : [37, 99, 235, 255]) : [0, 0, 0, 0]));
    }
    rows.push(Buffer.from(row));
  }
  const chunk = (type, data) => {
    const len = Buffer.alloc(4); len.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(type), data]);
    const crc = Buffer.alloc(4); crc.writeUInt32BE(crc32(body) >>> 0);
    return Buffer.concat([len, body, crc]);
  };
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(size, 0); ihdr.writeUInt32BE(size, 4); ihdr[8] = 8; ihdr[9] = 6;
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', ihdr), chunk('IDAT', deflateSync(Buffer.concat(rows))), chunk('IEND', Buffer.alloc(0))]);
}

function walk(dir) {
  return readdirSync(dir).flatMap((n) => { const p = join(dir, n); return statSync(p).isDirectory() ? walk(p) : [p]; }).sort();
}

export function zip(dir, outFile) {
  const files = walk(dir);
  const local = [], central = [];
  let offset = 0;
  for (const file of files) {
    const name = Buffer.from(relative(dir, file).split('\\').join('/'));
    const data = readFileSync(file);
    const packed = deflateRawSync(data);
    const crc = crc32(data) >>> 0;
    const h = Buffer.alloc(30); h.writeUInt32LE(0x04034b50, 0); h.writeUInt16LE(20, 4); h.writeUInt16LE(0x0800, 6); h.writeUInt16LE(8, 8);
    h.writeUInt32LE(0x21, 10); h.writeUInt32LE(crc, 14); h.writeUInt32LE(packed.length, 18); h.writeUInt32LE(data.length, 22); h.writeUInt16LE(name.length, 26);
    local.push(h, name, packed);
    const c = Buffer.alloc(46); c.writeUInt32LE(0x02014b50, 0); c.writeUInt16LE(20, 4); c.writeUInt16LE(20, 6); c.writeUInt16LE(0x0800, 8); c.writeUInt16LE(8, 10);
    c.writeUInt32LE(0x21, 12); c.writeUInt32LE(crc, 16); c.writeUInt32LE(packed.length, 20); c.writeUInt32LE(data.length, 24); c.writeUInt16LE(name.length, 28); c.writeUInt32LE(offset, 42);
    central.push(c, name);
    offset += h.length + name.length + packed.length;
  }
  const cd = Buffer.concat(central);
  const end = Buffer.alloc(22); end.writeUInt32LE(0x06054b50, 0); end.writeUInt16LE(files.length, 8); end.writeUInt16LE(files.length, 10); end.writeUInt32LE(cd.length, 12); end.writeUInt32LE(offset, 16);
  writeFileSync(outFile, Buffer.concat([...local, cd, end]));
}

export function build(target) {
  const out = join(root, 'dist', target);
  rmSync(out, { recursive: true, force: true });
  mkdirSync(out, { recursive: true });
  cpSync(join(root, 'src'), out, { recursive: true });
  mkdirSync(join(out, 'icons'));
  for (const s of [16, 32, 48, 128]) writeFileSync(join(out, 'icons', `icon-${s}.png`), png(s));
  const read = (f) => JSON.parse(readFileSync(join(root, 'manifest', f), 'utf8'));
  const manifest = mergeManifest(read('base.json'), read(`${target}.json`));
  writeFileSync(join(out, 'manifest.json'), `${JSON.stringify(manifest, null, 2)}\n`);
  zip(out, join(root, 'dist', `ai-agent-platform-${target}-${manifest.version}.zip`));
  return manifest;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  for (const t of TARGETS) console.log(`built ${t} ${build(t).version}`);
}
