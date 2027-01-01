// Records one clip per beat from a running MinusPod instance, using headless CDP screencast (default on macOS or when no X11 display is set) or Xvfb x11grab.
// Usage: MINUSPOD_SESSION=<session cookie> node shoot.mjs beats/<video>.mjs <phone|laptop|desktop> <beat...> [--display :97] [--cdp|--x11]
import { createRequire } from 'node:module';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { DEVICES, PAGE_CSS, POINTER, loadTargets, openContext, setShowInputs, sleep, hideSensitive, leakCheck, guard } from './helpers.mjs';

const D = path.dirname(fileURLToPath(import.meta.url));
const loadPlaywright = () => {
  for (const pkg of [path.join(D, 'package.json'), path.join(D, '../../../frontend/package.json')]) {
    try { return createRequire(pkg)('playwright'); } catch {}
  }
  throw new Error('playwright not found in recordings/ or frontend/');
};
const { chromium } = loadPlaywright();

const args = process.argv.slice(2);
const di = args.indexOf('--display'); const display = di >= 0 ? args.splice(di, 2)[1] : null;
const forceCdp = args.includes('--cdp'), forceX11 = args.includes('--x11');
const cleanArgs = args.filter((a) => a !== '--cdp' && a !== '--x11');
const [beatsFile, device, ...beatNames] = cleanArgs;
const DEV = DEVICES[device];
if (!DEV || !beatsFile || !beatNames.length) {
  console.error('usage: node shoot.mjs beats/<video>.mjs <phone|laptop|desktop> <beat...> [--display :N] [--cdp|--x11]');
  process.exit(2);
}
const useCdp = forceCdp || (!forceX11 && (process.platform === 'darwin' || (!display && !process.env.DISPLAY)));
const DISPLAY = display || DEV.display;
const T = loadTargets();

const { BEATS, SETTINGS = {} } = await import(pathToFileURL(path.resolve(beatsFile)).href);
const outDir = path.join(D, 'clips', path.basename(beatsFile, '.mjs'));
fs.mkdirSync(outDir, { recursive: true });

const launchBrowser = async () => {
  const channel = process.env.PLAYWRIGHT_CHANNEL || (useCdp && process.platform === 'darwin' ? 'chrome' : 'chromium');
  const common = ['--hide-scrollbars', '--disable-infobars', '--no-first-run', '--autoplay-policy=no-user-gesture-required'];
  const opts = useCdp
    ? { channel, headless: true, args: ['--disable-gpu', '--disable-dev-shm-usage', ...common] }
    : { channel, headless: false, env: { ...process.env, DISPLAY }, args: [`--force-device-scale-factor=${DEV.DSF}`, '--window-position=0,0', ...common] };
  try { return await chromium.launch(opts); }
  catch (err) {
    if (process.env.PLAYWRIGHT_CHANNEL) throw err;
    return await chromium.launch({ ...opts, channel: channel === 'chrome' ? 'chromium' : 'chrome' });
  }
};

const browser = await launchBrowser();
const ctx = await openContext(browser, T, device, { anonymous: !!SETTINGS.anonymous });
setShowInputs(!!SETTINGS.showInputs);
if (SETTINGS.pointer) await ctx.addInitScript(POINTER, device === 'phone' ? 30 : 24);
const page = await ctx.newPage();
const cdp = await ctx.newCDPSession(page);

if (!useCdp) {
  const { windowId } = await cdp.send('Browser.getWindowForTarget');
  await cdp.send('Browser.setWindowBounds', { windowId, bounds: { windowState: 'fullscreen' } });
  await page.goto(T.baseUrl + '/', { waitUntil: 'networkidle' });
  await sleep(6500);
  const viewport = () => page.evaluate(() => [window.innerWidth, window.innerHeight]);
  let inner = await viewport();
  if (inner[1] !== DEV.H / DEV.DSF) {
    const dy = (await page.evaluate(() => outerHeight - innerHeight)) || 85;
    await cdp.send('Browser.setWindowBounds', { windowId, bounds: { windowState: 'normal' } });
    await cdp.send('Browser.setWindowBounds', { windowId, bounds: { left: 0, top: -dy } });
    await sleep(500); inner = await viewport();
  }
  if (inner[0] !== DEV.W / DEV.DSF || inner[1] !== DEV.H / DEV.DSF) throw new Error(`viewport ${inner}; is the Xvfb screen ${DEV.W}x${DEV.H}?`);
}

async function recordCdp(name, beat, out) {
  const tmpDir = fs.mkdtempSync(path.join(outDir, `.frames-${name}-`));
  const frames = [];
  let writes = Promise.resolve(), seq = 0, t0 = Date.now();
  const pushFrame = (b64, ts) => {
    const file = `f${String(seq++).padStart(5, '0')}.png`;
    frames.push({ file, t: ts });
    const buf = Buffer.from(b64, 'base64');
    writes = writes.then(() => fs.promises.writeFile(path.join(tmpDir, file), buf));
  };
  const onFrame = ({ data, sessionId }) => {
    cdp.send('Page.screencastFrameAck', { sessionId }).catch(() => {});
    pushFrame(data, (Date.now() - t0) / 1000);
  };
  const init = await cdp.send('Page.captureScreenshot', { format: 'png' });
  t0 = Date.now();
  pushFrame(init.data, 0);
  cdp.on('Page.screencastFrame', onFrame);
  await cdp.send('Page.startScreencast', { format: 'png', maxWidth: DEV.W, maxHeight: DEV.H, everyNthFrame: 1 });
  await sleep(700);
  const stopGuard = guard(page, T, name);
  try {
    await beat.run(page, T);
    await stopGuard();
    await hideSensitive(page, T);
    await leakCheck(page, T, name + ' (end)');
  } finally {
    await stopGuard().catch(() => {});
    cdp.off('Page.screencastFrame', onFrame);
    await cdp.send('Page.stopScreencast').catch(() => {});
  }
  const endShot = await cdp.send('Page.captureScreenshot', { format: 'png' }).catch(() => null);
  const tEnd = (Date.now() - t0) / 1000;
  if (endShot) pushFrame(endShot.data, tEnd);
  await writes;

  const lines = [];
  for (let i = 0; i < frames.length; i++) {
    const nextT = i + 1 < frames.length ? frames[i + 1].t : tEnd + 0.04;
    const dur = Math.max(0.01, nextT - frames[i].t);
    lines.push(`file '${frames[i].file}'`, `duration ${dur.toFixed(4)}`);
  }
  lines.push(`file '${frames[frames.length - 1].file}'`);
  fs.writeFileSync(path.join(tmpDir, 'list.txt'), lines.join('\n') + '\n');
  const enc = spawnSync('ffmpeg', [
    '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', path.join(tmpDir, 'list.txt'),
    '-vf', `fps=30,scale=${DEV.W}:${DEV.H}:flags=lanczos`,
    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '12', '-pix_fmt', 'yuv420p', out,
  ], { stdio: 'inherit' });
  fs.rmSync(tmpDir, { recursive: true, force: true });
  if (enc.status !== 0) throw new Error(`ffmpeg failed on ${name}`);
  console.log('recorded', out, tEnd.toFixed(1), 's', `(${frames.length} cdp frames)`);
}

for (const name of beatNames) {
  const beat = BEATS[name]; if (!beat || beat.dev !== device) throw new Error(`no ${device} beat named ${name}`);
  await page.keyboard.press('Escape').catch(() => {});
  await page.unrouteAll({ behavior: 'ignoreErrors' }); if (beat.mock) await beat.mock(page, T);
  await page.goto(T.baseUrl + (typeof beat.url === 'function' ? beat.url(T) : beat.url), { waitUntil: 'networkidle' });
  await page.addStyleTag({ content: PAGE_CSS[device] || PAGE_CSS.other });
  await sleep(600);
  if (beat.prep) await beat.prep(page, T);
  await page.mouse.move(2, 2); await hideSensitive(page, T); await leakCheck(page, T, name);
  const out = `${outDir}/${name}.mp4`;
  if (useCdp) {
    await recordCdp(name, beat, out);
  } else {
    const ff = spawn('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'x11grab', '-draw_mouse', '0', '-framerate', '30', '-video_size', `${DEV.W}x${DEV.H}`, '-i', `${DISPLAY}.0+0,0`, '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '12', '-pix_fmt', 'yuv420p', out]);
    await sleep(700);
    const t0 = Date.now(), stopGuard = guard(page, T, name);
    try { await beat.run(page, T); await stopGuard(); await hideSensitive(page, T); await leakCheck(page, T, name + ' (end)'); }
    finally { await stopGuard().catch(() => {}); ff.kill('SIGINT'); await new Promise((r) => ff.on('close', r)); }
    console.log('recorded', out, ((Date.now() - t0) / 1000).toFixed(1), 's');
  }
}
await browser.close();
