// Renders a served RSS feed as a code card and loops it into a laptop-sized clip, for the Podcasting 2.0 video.
// Usage: node feedcard.mjs <feed.xml> [clips/p20/feedxml.mp4]
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { DEVICES } from './helpers.mjs';

const D = path.dirname(fileURLToPath(import.meta.url));
const loadPlaywright = () => {
  for (const pkg of [path.join(D, 'package.json'), path.join(D, '../../../frontend/package.json')]) {
    try { return createRequire(pkg)('playwright'); } catch {}
  }
  throw new Error('playwright not found in recordings/ or frontend/');
};
const { chromium } = loadPlaywright();

const [,, xmlFile, outFile = 'clips/p20/feedxml.mp4'] = process.argv;
if (!xmlFile) { console.error('usage: node feedcard.mjs <feed.xml> [out.mp4]'); process.exit(2); }
const esc = (t) => t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
let xml = fs.readFileSync(xmlFile, 'utf8').split('\n').filter((l) => !(l.trim().startsWith('<!--') && l.trim().endsWith('-->'))).join('\n');
const NAMESPACE_HOSTS = /^https?:\/\/(www\.)?(itunes\.com|podcastindex\.org|w3\.org|purl\.org)$/i;
xml = xml.replace(/https?:\/\/[^/\s"'<]+/g, (m) => (NAMESPACE_HOSTS.test(m) ? m : 'https://example.com')).replace(/(https?:\/\/[^\s"'<>?]+)\?[^\s"'<>]*/g, '$1');
const lines = xml.trim().split('\n').map((l) => esc(l)
  .replace(/(&lt;\/?)(podcast:[a-zA-Z]+)/g, '$1<b class="p2">$2</b>')
  .replace(/(&lt;\/?)([a-zA-Z]+(?::[a-zA-Z]+)?)(?=[ &>])/g, (m, a, tag) => tag.startsWith('podcast:') ? m : `${a}<span class="tag">${tag}</span>`)
  .replace(/(&quot;[^&]*&quot;)/g, '<span class="str">$1</span>'));
const fontBase = pathToFileURL(path.resolve(D, '../../../admin-dashboard/static/fonts')).href;
const page = `<!doctype html><html><head><meta charset="utf-8">
<style>
@font-face{font-family:'Roboto';font-weight:500;src:url('${fontBase}/roboto-latin-500-normal.woff2') format('woff2')}
@font-face{font-family:'Roboto';font-weight:700;src:url('${fontBase}/roboto-latin-700-normal.woff2') format('woff2')}
html,body{margin:0;background:#0D1017;color:#C5C3BD;width:1000px;height:900px;overflow:hidden}
.bar{height:64px;display:flex;align-items:center;padding:0 28px;background:#141821;border-bottom:1px solid #262C3A;font:500 20px Roboto,sans-serif;color:#9CA4B5}
.bar b{color:#C5C3BD;font-weight:700;margin-right:14px}
pre{margin:0;padding:26px 30px;font:400 18px/1.55 ui-monospace,'SF Mono','Roboto Mono',Menlo,monospace;color:#C5C3BD;white-space:pre}
.tag{color:#60A5FA} .p2{color:#05DF73;font-weight:600} .str{color:#E6B450}
</style></head><body>
<div class="bar"><b>Served feed</b> rss.xml with Podcasting 2.0 namespace</div>
<pre>${lines.join('\n')}</pre></body></html>`;
const html = path.resolve('work-feedcard.html'), png = path.resolve('work-feedcard.png');
fs.writeFileSync(html, page);
const { W, H, DSF } = DEVICES.laptop;
const channel = process.env.PLAYWRIGHT_CHANNEL || (process.platform === 'darwin' ? 'chrome' : 'chromium');
let browser;
try { browser = await chromium.launch({ channel, args: ['--disable-gpu', '--disable-dev-shm-usage'] }); }
catch { browser = await chromium.launch({ channel: channel === 'chrome' ? 'chromium' : 'chrome', args: ['--disable-gpu', '--disable-dev-shm-usage'] }); }
const p = await browser.newPage({ viewport: { width: W / DSF, height: H / DSF }, deviceScaleFactor: DSF });
await p.goto(pathToFileURL(html).href); await p.evaluate(() => document.fonts.ready); await p.screenshot({ path: png }); await browser.close();
fs.mkdirSync(path.dirname(outFile), { recursive: true });
const r = spawnSync('ffmpeg', ['-y', '-loglevel', 'error', '-loop', '1', '-framerate', '30', '-i', png, '-t', '8', '-vf', 'format=yuv420p', '-c:v', 'libx264', '-crf', '12', outFile], { stdio: 'inherit' });
fs.rmSync(html); fs.rmSync(png);
if (r.status) process.exit(r.status);
console.log('wrote', outFile, `${W}x${H}, 8 s`);
