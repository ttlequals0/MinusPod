import json, os, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from PIL import Image, ImageDraw, ImageFont, ImageFilter

# compose.py beats/<video>.json <portrait|landscape> [beat indexes]
# Frames each clip in a phone or laptop shape, adds the Ayu dark caption and framing, and joins beats with crossfades.
BEATS_FILE, MODE = sys.argv[1:3]
ONLY = sys.argv[3:]
D = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(D, '..', '..', '..'))
SPEC = json.load(open(BEATS_FILE))
VIDEO = os.path.splitext(os.path.basename(BEATS_FILE))[0]
CLIPS = f'{D}/clips/{VIDEO}'
FINAL = f"{D}/out/{SPEC['output']}{'-landscape' if MODE == 'landscape' else ''}.mp4"
OUT = f'{D}/work-{MODE}-{VIDEO}'; os.makedirs(OUT, exist_ok=True); os.makedirs(f'{D}/out', exist_ok=True)
FPS = 30
XF = 0.35  # crossfade between beats, seconds
DEVICES = json.load(open(f'{D}/devices.json'))
# Ayu dark design-contract tokens: background, foreground, muted-foreground, primary, teal, structural border, track.
BG = (13, 16, 23); FG = (197, 195, 189); MUTED = (156, 164, 181)
PRIMARY = (230, 180, 80); TEAL = (45, 212, 191); BORDER = (38, 44, 58); TRACK = (27, 31, 41)

def resolve_fonts():
    font_dir = os.path.join(REPO_ROOT, 'admin-dashboard', 'static', 'fonts')
    w_bold = os.path.join(font_dir, 'roboto-latin-700-normal.woff2')
    w_reg = os.path.join(font_dir, 'roboto-latin-400-normal.woff2')
    if os.path.exists(w_bold) and os.path.exists(w_reg):
        try:
            from fontTools.ttLib import TTFont
            cache = os.path.join(OUT, 'fonts'); os.makedirs(cache, exist_ok=True)
            t_bold, t_reg = os.path.join(cache, 'roboto-700.ttf'), os.path.join(cache, 'roboto-400.ttf')
            for src, dst in ((w_bold, t_bold), (w_reg, t_reg)):
                if not os.path.exists(dst):
                    f = TTFont(src); f.flavor = None; f.save(dst)
            return t_bold, t_reg
        except Exception:
            pass
    return '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf', '/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf'

F_BOLD, F_REG = resolve_fonts()

def resolve_logo(name):
    if not name:
        return None
    p = os.path.join(D, name)
    if os.path.exists(p):
        return p
    # Render frontend/public/logo-dark.svg to PNG via Chromium once when logo-dark.png is absent.
    svg = os.path.join(REPO_ROOT, 'frontend', 'public', 'logo-dark.svg')
    dst = os.path.join(OUT, 'logo-dark.png')
    if os.path.exists(dst):
        return dst
    if os.path.exists(svg):
        script = (
            "const {createRequire}=require('node:module'),fs=require('node:fs'),path=require('node:path');"
            "const {chromium}=createRequire(path.resolve('frontend/package.json'))('playwright');"
            "(async()=>{"
            "let b;try{b=await chromium.launch({channel:'chrome',args:['--disable-gpu','--disable-dev-shm-usage']});}"
            "catch{b=await chromium.launch({channel:'chromium',args:['--disable-gpu','--disable-dev-shm-usage']});}"
            "const p=await b.newPage({viewport:{width:960,height:300},deviceScaleFactor:2});"
            f"const svg=fs.readFileSync({json.dumps(svg)},'utf8');"
            "await p.setContent(`<body style=\"margin:0;background:transparent;display:flex;align-items:center;justify-content:center;width:960px;height:300px\">${svg.replace('<svg','<svg style=\"width:900px;height:auto\"')}</body>`);"
            f"await p.locator('svg').screenshot({{path:{json.dumps(dst)},omitBackground:true}});"
            "await b.close();})();"
        )
        subprocess.run(['node', '-e', script], cwd=REPO_ROOT, check=True)
        return dst
    return None

if MODE == 'portrait':
    W, H = 1080, 1920
    PHONE = dict(w=700, h=1515, x=190, y=345, r=64)
    DESK = dict(w=1000, h=1250, x=40, y=380, r=40)
else:
    W, H = 1920, 1080
    PHONE = dict(w=440, h=952, x=1300, y=64, r=44)
    DESK = dict(w=1180, h=940, x=668, y=70, r=28)

def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode: print(r.stderr[-3000:]); sys.exit(1)

def wrap(draw, text, font, maxw):
    words, lines, cur = text.split(), [], ''
    for w in words:
        t = (cur + ' ' + w).strip()
        if draw.textlength(t, font=font) <= maxw: cur = t
        else: lines.append(cur); cur = w
    if cur: lines.append(cur)
    return lines

def caption_png(path, head, sub, dev_kind):
    im = Image.new('RGBA', (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    if MODE == 'portrait':
        fh, fs, maxw, y, lh, ls = ImageFont.truetype(F_BOLD, 60), ImageFont.truetype(F_REG, 36), W - 144, 128, 72, 46
    else:
        fh, fs, lh, ls = ImageFont.truetype(F_BOLD, 54), ImageFont.truetype(F_REG, 34), 66, 44
        maxw, y = (1000, 360) if dev_kind == 'phone' else (520, 300)
    d.rounded_rectangle((72, y - 34, 120, y - 30), 2, fill=PRIMARY + (255,))
    for line in wrap(d, head, fh, maxw): d.text((72, y), line, font=fh, fill=FG); y += lh
    if sub:
        y += 10
        for line in wrap(d, sub, fs, maxw): d.text((72, y), line, font=fs, fill=MUTED); y += ls
    im.save(path)

def device_pngs(w, h, r):
    tag = f'{w}x{h}r{r}'
    mask = Image.new('L', (w, h), 0); ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), r, fill=255); mask.save(f'{OUT}/{tag}-mask.png')
    pad = 90; sh = Image.new('RGBA', (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((pad, pad + 18, pad + w, pad + h + 18), r, fill=(0, 0, 0, 150))
    sh = sh.filter(ImageFilter.GaussianBlur(34)); sh.save(f'{OUT}/{tag}-shadow.png')
    bd = Image.new('RGBA', (w, h), (0, 0, 0, 0)); ImageDraw.Draw(bd).rounded_rectangle((0, 0, w - 1, h - 1), r, outline=BORDER + (255,), width=2); bd.save(f'{OUT}/{tag}-border.png')
    return tag, pad

def card_png(path, title, sub, small=None, logo=None):
    im = Image.new('RGBA', (W, H), BG + (255,)); d = ImageDraw.Draw(im)
    y = 700 if MODE == 'portrait' else 300
    if logo:
        lg = Image.open(logo).convert('RGBA'); lg.thumbnail((640, 200)); im.alpha_composite(lg, ((W - lg.width) // 2, y)); y += lg.height + 64
    ft = ImageFont.truetype(F_BOLD, 74)
    fs2 = ImageFont.truetype(F_REG, 42) if title else ImageFont.truetype(F_BOLD, 50)
    fsm = ImageFont.truetype(F_REG, 34)
    maxw = W - 160 if MODE == 'portrait' else W - 400
    for line in wrap(d, title, ft, maxw): d.text(((W - d.textlength(line, font=ft)) / 2, y), line, font=ft, fill=FG); y += 88
    y += 10
    for line in wrap(d, sub, fs2, maxw): d.text(((W - d.textlength(line, font=fs2)) / 2, y), line, font=fs2, fill=MUTED); y += 54
    if small:
        y += 42; d.text(((W - d.textlength(small, font=fsm)) / 2, y), small, font=fsm, fill=TEAL)
    im.convert('RGB').save(path)

def clip_geometry(beat):
    """The device box a clip is framed in, and the ffmpeg filter that trims and scales the source into it."""
    dur, start = beat['dur'], beat.get('start', 0)
    if beat['dev'] == 'phone':
        dev = PHONE
        pre = f"[0:v]trim=start={start}:duration={dur},setpts=PTS-STARTPTS,fps={FPS},scale={dev['w']}:{dev['h']}:flags=lanczos[clip]"
        return dev, pre
    cx, cy, cw, ch = beat['crop']; ex, ey = beat.get('crop_end', (cx, cy))
    if MODE == 'portrait':
        h = int(round(1000 * ch / cw / 2) * 2)
        dev = dict(DESK, h=h, y=max(360, (H - h) // 2 + 60))
    else:
        dev = DESK; ih = DEVICES[beat['dev']]['H']
        nch = min(ih, int(cw * dev['h'] / dev['w'])); ncw = int(nch * dev['w'] / dev['h']) // 2 * 2
        cx, ex = cx + (cw - ncw) // 2, ex + (cw - ncw) // 2; cy = max(0, cy + (ch - nch) // 2); ey = max(0, ey + (ch - nch) // 2)
        cw, ch = ncw, nch
    pre = (f"[0:v]trim=start={start}:duration={dur},setpts=PTS-STARTPTS,fps={FPS},"
           f"crop={cw}:{ch}:x='min(max(0,{cx}+({ex}-{cx})*t/{dur}),iw-{cw})':y='min(max(0,{cy}+({ey}-{cy})*t/{dur}),ih-{ch})',"
           f"scale={dev['w']}:{dev['h']}:flags=lanczos[clip]")
    return dev, pre

def segment_clip(beat, idx):
    dur = beat['dur']; src = f"{CLIPS}/{beat['clip']}.mp4"
    dev, pre = clip_geometry(beat)
    tag, pad = f"{dev['w']}x{dev['h']}r{dev['r']}", 90
    cap = f'{OUT}/cap-{idx}.png'; caption_png(cap, beat['head'], beat.get('sub'), beat['dev'])
    fc = (f"color=c=0x{BG[0]:02x}{BG[1]:02x}{BG[2]:02x}:s={W}x{H}:r={FPS}:d={dur}[bg];"
          f"{pre};[clip][1:v]alphamerge[rounded];"
          f"[bg][2:v]overlay={dev['x'] - pad}:{dev['y'] - pad}[b1];"
          f"[b1][rounded]overlay={dev['x']}:{dev['y']}[b2];"
          f"[b2][3:v]overlay={dev['x']}:{dev['y']}[b3];"
          f"[4:v]format=rgba,fade=t=in:st=0.15:d=0.45:alpha=1[cap];[b3][cap]overlay=0:0:shortest=1,format=yuv420p[v]")
    out = f'{OUT}/seg-{idx:02d}.mp4'
    run(['ffmpeg', '-y', '-loglevel', 'error', '-i', src, '-loop', '1', '-i', f'{OUT}/{tag}-mask.png', '-loop', '1', '-i', f'{OUT}/{tag}-shadow.png',
         '-loop', '1', '-i', f'{OUT}/{tag}-border.png', '-loop', '1', '-i', cap, '-filter_complex', fc, '-map', '[v]', '-t', str(dur),
         '-c:v', 'libx264', '-crf', '12', '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-r', str(FPS), out])
    return out

def segment_card(beat, idx):
    png = f'{OUT}/card-{idx}.png'; card_png(png, beat['head'], beat.get('sub', ''), beat.get('small'), beat.get('logo'))
    dur = beat['dur']; out = f'{OUT}/seg-{idx:02d}.mp4'
    fc = f"[0:v]scale={W*2}:{H*2},zoompan=z='1+0.04*on/({dur*FPS})':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={int(dur*FPS)}:s={W}x{H}:fps={FPS},format=yuv420p[v]"
    run(['ffmpeg', '-y', '-loglevel', 'error', '-loop', '1', '-i', png, '-filter_complex', fc, '-map', '[v]', '-t', str(dur), '-c:v', 'libx264', '-crf', '12', '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-r', str(FPS), out])
    return out

def concat(segs, durs, final, card_start, card_end):
    inputs = [a for s in segs for a in ('-i', s)]
    fc, prev, offset = [], '[0:v]', 0.0
    for i in range(1, len(segs)):
        offset += durs[i - 1] - XF
        tag = '[joined]' if i == len(segs) - 1 else f'[x{i}]'
        fc.append(f"{prev}[{i}:v]xfade=transition=fade:duration={XF}:offset={offset:.3f}{tag}"); prev = tag
    total = sum(durs) - XF * (len(segs) - 1)
    # Add a 4 px Ayu gold bottom progress bar between opening and closing cards.
    bar_on = f"between(t,{card_start:.3f},{max(card_start + 0.1, total - card_end):.3f})"
    bar_span = max(1.0, total - card_start - card_end)
    fc.append(
        f"color=c=0x{PRIMARY[0]:02x}{PRIMARY[1]:02x}{PRIMARY[2]:02x}:s={W}x4:r={FPS}:d={total + 1:.3f}[pbar];"
        f"[joined]drawbox=x=0:y=ih-4:w=iw:h=4:color=0x{TRACK[0]:02x}{TRACK[1]:02x}{TRACK[2]:02x}:t=fill:enable='{bar_on}'[jtrk];"
        f"[jtrk][pbar]overlay=x='-W+W*min(1,max(0,(t-{card_start:.3f})/{bar_span:.3f}))':y=H-4:enable='{bar_on}'[v]"
    )
    run(['ffmpeg', '-y', '-loglevel', 'error', *inputs, '-filter_complex', ';'.join(fc), '-map', '[v]', '-c:v', 'libx264', '-crf', str(SPEC.get('crf', 18)), '-preset', 'slow', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', '-r', str(FPS), final])

beats = SPEC['beats']
for b in beats:
    if 'logo' in b: b['logo'] = resolve_logo(b['logo'])
chosen = [(i, b) for i, b in enumerate(beats) if not ONLY or str(i) in ONLY]
for dev in {tuple(sorted(clip_geometry(b)[0].items())) for _, b in chosen if not b.get('card')}:
    d = dict(dev); device_pngs(d['w'], d['h'], d['r'])
with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
    segs = list(pool.map(lambda ib: segment_card(ib[1], ib[0]) if ib[1].get('card') else segment_clip(ib[1], ib[0]), chosen))
durs = [b['dur'] for _, b in chosen]
for (i, b), seg in zip(chosen, segs): print('seg', i, b.get('clip', 'card'), os.path.basename(seg))
if not ONLY:
    card_start = durs[0] - XF if beats[0].get('card') else 0.0
    card_end = durs[-1] - XF if beats[-1].get('card') else 0.0
    concat(segs, durs, FINAL, card_start, card_end); print('done', round(sum(durs) - XF * (len(durs) - 1), 1), 's')
