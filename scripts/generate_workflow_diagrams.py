#!/usr/bin/env python3
"""Generate MinusPod workflow diagrams as light and dark SVGs from index.css tokens.

Tokens are parsed from frontend/src/index.css (:root and .dark); shapes and
contrast rules follow design-guide/UI-CONTRACT.md.
"""

import colorsys
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
INDEX_CSS = ROOT / "frontend" / "src" / "index.css"
FONT = "Roboto, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
W = 960
M = 24
INNER = W - 2 * M


def _hsl_to_hex(expr):
    h, s, l = (float(v) for v in re.findall(r"[\d.]+", expr)[:3])
    r, g, b = colorsys.hls_to_rgb(h / 360.0, l / 100.0, s / 100.0)
    return "#%02X%02X%02X" % (round(r * 255), round(g * 255), round(b * 255))


def _hex_to_rgb(hx):
    return tuple(int(hx[i:i + 2], 16) for i in (1, 3, 5))


def tint(hexc, base, alpha=0.20):
    """Alpha-blend a hex accent over a base hex surface."""
    r, g, b = _hex_to_rgb(hexc)
    br, bg, bb = _hex_to_rgb(base)
    mix = lambda c, d: round(alpha * c + (1 - alpha) * d)
    return "#%02X%02X%02X" % (mix(r, br), mix(g, bg), mix(b, bb))


def _luminance(hx):
    def ch(v):
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = _hex_to_rgb(hx)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast_ratio(a, b):
    la, lb = _luminance(a), _luminance(b)
    if la < lb:
        la, lb = lb, la
    return (la + 0.05) / (lb + 0.05)


def _parse_css_block(css_text, selector):
    start = css_text.index(selector + " {")
    body = css_text[css_text.index("{", start) + 1:css_text.index("}", start)]
    return {
        k: _hsl_to_hex(v.strip())
        for k, v in re.findall(r"--([\w-]+):\s*([^;]+);", body)
        if "%" in v
    }


def load_tokens():
    css_text = INDEX_CSS.read_text(encoding="utf-8")
    out = {}
    for mode, sel in (("light", ":root"), ("dark", ".dark")):
        raw = _parse_css_block(css_text, sel)
        bg = raw["background"]
        card = raw["card"]
        muted = raw["muted"]
        muted_fg = raw["muted-foreground"]
        # Nested panels follow UI-CONTRACT subCard (bg-muted/40); dark border strengthens slightly inside cards.
        sub_card = tint(muted, card, 0.40) if mode == "light" else tint(bg, card, 0.42)
        group_bg = tint(muted, bg, 0.35) if mode == "light" else tint(card, bg, 0.42)
        inner_border = raw["border"] if mode == "light" else tint(muted_fg, card, 0.20)
        tokens = dict(
            mode=mode,
            bg=bg,
            card=card,
            subCard=sub_card,
            groupBg=group_bg,
            fg=raw["foreground"],
            cardFg=raw["card-foreground"],
            muted=muted,
            mutedFg=muted_fg,
            secondary=raw["secondary"],
            secondaryFg=raw["secondary-foreground"],
            border=raw["border"] if mode == "light" else inner_border,
            outerBorder=raw["border"],
            primary=raw["primary"],
            primaryOnTint=raw["primary-on-tint"],
            destructive=raw["destructive"],
            destructiveOnTint=raw["destructive-on-tint"],
            success=raw["success"],
            successOnTint=raw["success-on-tint"],
            warning=raw["warning"],
            warningOnTint=raw["warning-on-tint"],
            purple=raw["c-purple"],
            purpleOnTint=raw["c-purple-on-tint"],
            blue=raw["c-blue"],
            blueOnTint=raw["c-blue-on-tint"],
            teal=raw["c-teal"],
            tealOnTint=raw["c-teal-on-tint"],
        )
        _verify_tokens(tokens)
        out[mode] = tokens
    return out["light"], out["dark"]


def _verify_tokens(t):
    """Fail fast if any core or on-tint text pairing drops below UI-CONTRACT floors."""
    assert contrast_ratio(t["fg"], t["bg"]) >= 9.5, f"{t['mode']} fg/bg"
    assert contrast_ratio(t["cardFg"], t["card"]) >= 9.5, f"{t['mode']} cardFg/card"
    assert contrast_ratio(t["mutedFg"], t["card"]) >= 7.0, f"{t['mode']} mutedFg/card"
    assert contrast_ratio(t["mutedFg"], t["bg"]) >= 7.0, f"{t['mode']} mutedFg/bg"
    assert contrast_ratio(t["secondaryFg"], t["muted"]) >= 4.5, f"{t['mode']} neutral badge"
    for tone in ("primary", "destructive", "success", "warning", "purple", "blue", "teal"):
        ont = t[f"{tone}OnTint"]
        for alpha in (0.12, 0.20):
            bg20 = tint(t[tone], t["card"], alpha)
            ratio = contrast_ratio(ont, bg20)
            assert ratio >= 4.5, f"{t['mode']} {tone} on {alpha}: {ratio:.2f}"


LIGHT, DARK = load_tokens()


def text_w(s, size=12, weight=400):
    """Estimate Roboto pixel width for badge and pill sizing."""
    total = 0.0
    for ch in s:
        if ch in " ilI1.,:;!'|()[]":
            total += 0.30
        elif ch in "ftjr-/":
            total += 0.37
        elif ch in "mwMW@%&":
            total += 0.84
        elif ch.isupper():
            total += 0.67
        elif ch.isdigit():
            total += 0.56
        else:
            total += 0.54
    scale = 1.04 if weight >= 500 else 1.0
    return total * size * scale


def tone_colors(t, tone):
    """Return (accent, on_tint_text, badge_fill) for a semantic or neutral tone."""
    if tone == "neutral":
        return t["mutedFg"], t["secondaryFg"], t["muted"]
    acc = t[tone]
    return acc, t[f"{tone}OnTint"], tint(acc, t["card"], 0.20)


class Canvas:
    def __init__(self, t, w, h, title):
        self.t = t
        self.w = w
        self.h = h
        self.title = title
        self.o = []
        self.defs = []
        self._clip_id = 0

    def _next_clip(self, x, y, w, h, r):
        self._clip_id += 1
        cid = f"c{self._clip_id}"
        self.defs.append(
            f'<clipPath id="{cid}">'
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}"/></clipPath>'
        )
        return cid

    def esc(self, s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def text(self, x, y, s, size=13, fill=None, weight=400, anchor="start",
             spacing=None, upper=False):
        fill = fill or self.t["cardFg"]
        s = s.upper() if upper else s
        extra = f' letter-spacing="{spacing}"' if spacing else ""
        self.o.append(
            f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" font-size="{size}" '
            f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}"{extra}>'
            f'{self.esc(s)}</text>'
        )

    def eyebrow(self, x, y, s, anchor="start", tone=None):
        fill = self.t[f"{tone}OnTint"] if tone else self.t["mutedFg"]
        self.text(x, y, s, size=12, fill=fill, weight=600, anchor=anchor,
                  spacing="0.06em", upper=True)

    def card(self, x, y, w, h, fill=None, stroke=None, r=8, sw=1, dash=None,
             accent=None, accent_side="left"):
        t = self.t
        fill = fill or t["card"]
        stroke = stroke or t["border"]
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.o.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>'
        )
        if accent:
            acc = t[accent] if accent in t else accent
            cid = self._next_clip(x, y, w, h, r)
            if accent_side == "left":
                self.o.append(
                    f'<rect x="{x}" y="{y}" width="4" height="{h}" '
                    f'fill="{acc}" clip-path="url(#{cid})"/>'
                )
            elif accent_side == "top":
                self.o.append(
                    f'<rect x="{x}" y="{y}" width="{w}" height="4" '
                    f'fill="{acc}" clip-path="url(#{cid})"/>'
                )

    def tinted_card(self, x, y, w, h, tone, alpha=0.12, r=8, dash=None,
                    accent_side=None):
        t = self.t
        acc = t[tone]
        fill = tint(acc, t["card"], alpha)
        stroke = acc if not accent_side else t["border"]
        self.card(x, y, w, h, fill=fill, stroke=stroke, r=r, dash=dash,
                  accent=tone if accent_side else None,
                  accent_side=accent_side or "left")

    def badge(self, x, y, label, tone="neutral", align="left", min_w=0):
        """UI-CONTRACT badgeBase: 12px medium sentence-case, 4px radius, 20% tint + on-tint."""
        _, fg, bg = tone_colors(self.t, tone)
        cw = max(min_w, round(text_w(label, 12, 500) + 18))
        bx = x - cw if align == "right" else x
        self.o.append(
            f'<rect x="{bx:.1f}" y="{y:.1f}" width="{cw}" height="22" rx="4" fill="{bg}"/>'
        )
        self.text(bx + cw / 2, y + 15.2, label, size=12, fill=fg, weight=500, anchor="middle")
        return cw

    def step_chip(self, x, y, num, tone="neutral"):
        _, fg, bg = tone_colors(self.t, tone)
        self.o.append(
            f'<rect x="{x}" y="{y}" width="26" height="22" rx="4" fill="{bg}"/>'
        )
        self.text(x + 13, y + 15.2, num, size=12, fill=fg, weight=600, anchor="middle")

    def callout(self, x, y, w, lines, tone="neutral", badge=None, dash=None, min_h=0):
        """Structured note card: quiet subCard for neutral info, tinted card for semantic notes."""
        t = self.t
        lh = 18
        top_pad = 50 if badge else 24
        h = max(min_h, top_pad + lh * (len(lines) - 1) + 14)
        if tone == "neutral":
            self.card(x, y, w, h, fill=t["subCard"], stroke=t["border"], r=8, dash=dash)
        else:
            acc = t[tone]
            self.card(x, y, w, h, fill=tint(acc, t["card"], 0.10), stroke=acc, r=8, dash=dash)
        if badge:
            self.badge(x + 14, y + 12, badge, tone=tone)
        for i, ln in enumerate(lines):
            self.text(x + 14, y + top_pad + lh * i, ln, size=12.5, fill=t["cardFg"])
        return h

    def rule(self, x1, y, x2, color=None, sw=1):
        self.o.append(
            f'<line x1="{x1}" y1="{y}" x2="{x2}" y2="{y}" '
            f'stroke="{color or self.t["border"]}" stroke-width="{sw}"/>'
        )

    def path(self, d, tone="muted", dash=None, arrow_end=False, sw=1.5):
        color = self.t["mutedFg"] if tone == "muted" else self.t[tone]
        ds = f' stroke-dasharray="{dash}"' if dash else ""
        mk = f' marker-end="url(#ar-{tone})"' if arrow_end else ""
        self.o.append(
            f'<path d="{d}" stroke="{color}" stroke-width="{sw}" '
            f'fill="none" stroke-linecap="round" stroke-linejoin="round"{ds}{mk}/>'
        )

    def arrow(self, x1, y1, x2, y2, tone="muted", dash=None):
        self.path(f"M {x1} {y1} L {x2} {y2}", tone=tone, dash=dash, arrow_end=True)

    def pill_label(self, x, y, s, tone="muted", bg=None):
        """Connector label on a canvas-colored pill so lines never cross glyphs."""
        bg = bg or self.t["bg"]
        fill = self.t["mutedFg"] if tone == "muted" else self.t[f"{tone}OnTint"]
        pw = round(text_w(s, 12, 500) + 12)
        self.o.append(
            f'<rect x="{x - pw / 2:.1f}" y="{y - 12:.1f}" width="{pw}" height="18" '
            f'rx="4" fill="{bg}"/>'
        )
        self.text(x, y + 1, s, size=12, fill=fill, weight=500, anchor="middle")

    def ribbon(self, x, y, w, segs, h=34, r=6):
        """Episode timeline bar. segs = [(units, kind, label)] for show|ad|gone|keep|beep."""
        t = self.t
        cid = self._next_clip(x, y, w, h, r)
        self.o.append(f'<g clip-path="url(#{cid})">')
        total = sum(s[0] for s in segs)
        cx = float(x)
        for idx, (units, kind, label) in enumerate(segs):
            sw_ = w * units / total
            if kind == "show":
                fill, fg = tint(t["primary"], t["card"], 0.20), t["primaryOnTint"]
            elif kind == "ad":
                fill, fg = tint(t["destructive"], t["card"], 0.20), t["destructiveOnTint"]
            elif kind == "keep":
                fill, fg = tint(t["success"], t["card"], 0.20), t["successOnTint"]
            elif kind == "beep":
                fill, fg = tint(t["blue"], t["card"], 0.20), t["blueOnTint"]
            else:
                fill, fg = t["muted"], t["secondaryFg"]
            self.o.append(
                f'<rect x="{cx:.1f}" y="{y}" width="{sw_ + 0.5:.1f}" height="{h}" fill="{fill}"/>'
            )
            if kind == "ad":
                self.o.append(
                    f'<rect x="{cx:.1f}" y="{y}" width="{sw_:.1f}" height="{h}" fill="url(#hatch)"/>'
                )
            elif kind == "gone":
                self.o.append(
                    f'<rect x="{cx:.1f}" y="{y}" width="{sw_:.1f}" height="{h}" fill="url(#hatchq)"/>'
                )
            if label and sw_ > text_w(label, 12, 500) + 10:
                self.text(cx + sw_ / 2, y + h / 2 + 4.3, label, size=12,
                          fill=fg, weight=500, anchor="middle")
            cx += sw_
            if idx < len(segs) - 1:
                self.o.append(
                    f'<line x1="{cx:.1f}" y1="{y}" x2="{cx:.1f}" y2="{y + h}" '
                    f'stroke="{t["card"]}" stroke-width="2"/>'
                )
        self.o.append("</g>")
        self.o.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" '
            f'fill="none" stroke="{t["border"]}" stroke-width="1"/>'
        )

    def render(self):
        t = self.t
        marker_tones = {
            "muted": t["mutedFg"],
            "primary": t["primary"],
            "success": t["success"],
            "warning": t["warning"],
            "destructive": t["destructive"],
            "purple": t["purple"],
            "blue": t["blue"],
            "teal": t["teal"],
        }
        markers = "".join(
            f'<marker id="ar-{k}" viewBox="0 0 10 10" refX="8.5" refY="5" '
            f'markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">'
            f'<path d="M 0 1.2 L 9 5 L 0 8.8 z" fill="{col}"/></marker>'
            for k, col in marker_tones.items()
        )
        patterns = (
            f'<pattern id="hatch" width="8" height="8" patternTransform="rotate(45)" '
            f'patternUnits="userSpaceOnUse">'
            f'<line x1="0" y1="0" x2="0" y2="8" stroke="{t["destructive"]}" '
            f'stroke-width="2" opacity="0.22"/></pattern>'
            f'<pattern id="hatchq" width="8" height="8" patternTransform="rotate(45)" '
            f'patternUnits="userSpaceOnUse">'
            f'<line x1="0" y1="0" x2="0" y2="8" stroke="{t["mutedFg"]}" '
            f'stroke-width="1.5" opacity="0.18"/></pattern>'
        )
        defs = markers + patterns + "".join(self.defs)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" '
            f'width="{self.w}" height="{self.h}" role="img" '
            f'aria-label="{self.esc(self.title)}">'
            f'<title>{self.esc(self.title)}</title>'
            f'<defs>{defs}</defs>'
            f'<rect width="{self.w}" height="{self.h}" fill="{t["bg"]}"/>'
            + "".join(self.o)
            + "</svg>"
        )


# ====================================================================
# Diagram 1: The job (hero)
# ====================================================================
def d_hero(t):
    c = Canvas(t, W, 272, "Episode before and after processing")
    c.card(M, 20, INNER, 232)
    c.text(44, 54, "One episode", size=18, weight=600)
    c.badge(W - 44, 36, "18 min saved", tone="success", align="right")
    c.rule(44, 68, W - 44)

    full, total_min = 872.0, 62.0
    c.eyebrow(44, 92, "As published")
    c.eyebrow(W - 44, 92, "62 min", anchor="end")
    c.ribbon(44, 102, full, [
        (5, "ad", "Pre-roll"),
        (19, "show", "Show content"),
        (8, "ad", "Mid-roll"),
        (25, "show", "Show content"),
        (5, "ad", "Post-roll"),
    ], h=38)

    c.arrow(480, 144, 480, 174, tone="primary")
    c.text(494, 163, "Ads detected and removed", size=12, fill=t["primaryOnTint"], weight=500)

    kept = full * 44.0 / total_min
    c.eyebrow(44, 194, "As served")
    c.eyebrow(W - 44, 194, "44 min", anchor="end")
    c.ribbon(44, 204, kept, [
        (19, "show", "Show content"),
        (25, "show", "Show content"),
    ], h=38)
    rem_x = 44 + kept + 8
    rem_w = full - kept - 8
    c.card(rem_x, 204, rem_w, 38, fill=t["subCard"], stroke=t["border"], r=6, dash="5 4")
    c.text(rem_x + rem_w / 2, 227.5, "18 min of ads removed", size=12,
           fill=t["mutedFg"], weight=500, anchor="middle")
    return c.render()


# ====================================================================
# Diagram 2: How work arrives
# ====================================================================
def d_arrive(t):
    c = Canvas(t, W, 362, "How episodes enter the processing queue")
    c.eyebrow(M, 34, "Triggers")
    c.eyebrow(388, 34, "Queue")
    c.eyebrow(668, 34, "Pipeline")

    triggers = [
        ("Scheduled poll", "Default every 15 minutes", None),
        ("Publisher announce", "Instant via Podping", "Optional"),
        ("Listener presses play", "Starts on demand", None),
    ]
    ys = []
    for i, (title, sub, tag) in enumerate(triggers):
        y = 48 + i * 80
        cy = y + 34
        ys.append(cy)
        c.card(M, y, 304, 68)
        c.text(42, y + 28, title, size=14, weight=600)
        c.text(42, y + 48, sub, size=12.5, fill=t["mutedFg"])
        if tag:
            c.badge(M + 304 - 14, y + 12, tag, tone="neutral", align="right")

    # Orthogonal collector rail into Queue: one crisp arrowhead, zero overlap.
    bus_x = 356
    mid_y = ys[1]
    for cy in ys:
        c.path(f"M {M + 304} {cy} L {bus_x} {cy}", tone="muted")
    c.path(f"M {bus_x} {ys[0]} L {bus_x} {ys[-1]}", tone="muted")
    c.arrow(bus_x, mid_y, 388, mid_y, tone="purple")

    c.tinted_card(388, mid_y - 44, 200, 88, tone="purple", alpha=0.14)
    c.text(488, mid_y - 8, "Queue", size=16, fill=t["purpleOnTint"], weight=600, anchor="middle")
    c.text(488, mid_y + 14, "One episode at a time", size=12.5, fill=t["cardFg"], anchor="middle")

    c.arrow(588, mid_y, 668, mid_y, tone="primary")
    c.text(628, mid_y - 10, "Next in line", size=12, fill=t["mutedFg"], anchor="middle")

    c.card(668, mid_y - 44, 268, 88, accent="primary")
    c.text(688, mid_y - 8, "Pipeline", size=15, weight=600)
    c.text(688, mid_y + 14, "Runs once, then served from disk", size=12.5, fill=t["mutedFg"])

    c.callout(388, 256, 548, [
        "Only the leader worker runs episodes. A play request that reaches",
        "another worker is queued and picked up within 30 seconds.",
    ], tone="neutral", badge="One runner")
    return c.render()


# ====================================================================
# Diagram 3: The Whisper pool
# ====================================================================
def d_pool(t):
    c = Canvas(t, W, 442, "The Whisper pool transcribes several episodes concurrently")
    c.eyebrow(M, 34, "Waiting")
    c.eyebrow(750, 34, "Then")

    for i, ep in enumerate(("Episode 5", "Episode 6", "Episode 7")):
        y = 54 + i * 74
        c.card(M, y, 196, 62, accent="purple")
        c.text(42, y + 26, ep, size=14, weight=600)
        c.badge(42, y + 34, "Queued", tone="purple")

    px, py, pw, ph = 286, 42, 392, 268
    c.arrow(M + 196, 159, px, 159, tone="purple")
    c.text(253, 149, "Slot frees", size=12, fill=t["mutedFg"], anchor="middle")

    c.tinted_card(px, py, pw, ph, tone="primary", alpha=0.08)
    c.text(px + 18, py + 29, "Whisper pool", size=16, fill=t["primaryOnTint"], weight=600)
    c.badge(px + pw - 16, py + 12, "Up to 4 at once", tone="primary", align="right")
    for i in range(4):
        sy = py + 50 + i * 52
        c.card(px + 16, sy, pw - 32, 42)
        c.text(px + 32, sy + 26, f"Episode {i + 1}", size=13.5, weight=500)
        c.badge(px + pw - 28, sy + 10, "Transcribing", tone="primary", align="right")

    c.arrow(px + pw, 176, 750, 176, tone="primary")
    c.text(714, 166, "Ready", size=12, fill=t["mutedFg"], anchor="middle")

    c.card(750, 132, 186, 88, accent="primary")
    c.text(768, 168, "The pipeline", size=15, weight=600)
    c.text(768, 190, "Detect, cut, serve", size=12.5, fill=t["mutedFg"])

    c.callout(M, 336, 448, [
        "Four is an example, not the default.",
        "WHISPER_POOL_MAX_EPISODES accepts 1 to 16 (default 1).",
    ], tone="neutral", badge="Configurable")
    c.callout(488, 336, 448, [
        "Activates only on the remote Whisper API backend.",
        "Disabled by default; local backends stay at 1 episode.",
    ], tone="warning", badge="When it runs")
    return c.render()


# ====================================================================
# Diagram 3b: Streaming JIT
# ====================================================================
def d_streaming(t):
    c = Canvas(t, W, 668, "Streaming JIT processes chunks on the stream lane and queues a follow-up full run")

    # Band 1: Play request admission
    c.eyebrow(M, 32, "1. Admission")
    c.eyebrow(632, 32, "Fallback")

    c.card(M, 42, 232, 88)
    c.text(40, 68, "Play request", size=15, weight=600)
    c.text(40, 88, "Unprocessed episode", size=12.5, fill=t["mutedFg"])
    c.badge(40, 98, "STREAM_JIT_ENABLED", tone="primary")

    c.arrow(M + 232, 86, 294, 86, tone="primary")

    c.tinted_card(294, 42, 260, 88, tone="primary", alpha=0.14)
    c.text(312, 68, "Stream lane open", size=15, fill=t["primaryOnTint"], weight=600)
    c.text(312, 90, "Holds HTTP response open", size=12.5, fill=t["cardFg"])
    c.text(312, 110, "Default: 1 slot (range 0 to 8)", size=12, fill=t["mutedFg"])

    c.arrow(554, 86, 632, 86, tone="purple", dash="4 4")
    c.text(593, 76, "Otherwise", size=12, fill=t["mutedFg"], anchor="middle")

    c.tinted_card(632, 42, 304, 88, tone="purple", alpha=0.12)
    c.text(650, 68, "Normal HTTP 503 and queue", size=14.5, fill=t["purpleOnTint"], weight=600)
    c.text(650, 90, "Paused, full, Culvert, or YouTube", size=12.5, fill=t["cardFg"])
    c.text(650, 110, "Returns 503 with Retry-After", size=12, fill=t["mutedFg"])

    c.arrow(424, 130, 424, 168, tone="primary")
    c.text(438, 153, "Slot claimed", size=12, fill=t["primaryOnTint"], weight=500)

    # Band 2: Stream lane chunk loop
    b2y, b2h = 168, 188
    c.tinted_card(M, b2y, INNER, b2h, tone="primary", alpha=0.06)
    c.eyebrow(42, b2y + 24, "2. Stream lane (chunked preview)", tone="primary")
    c.badge(W - 42, b2y + 8, "First chunk 30 s, then 60 s", tone="primary", align="right")

    steps = [
        ("Download chunk", "Streams original audio", "Up to 60 s lookahead", "primary", None),
        ("Transcribe", "Active backend", "Chunk by chunk", "primary", None),
        ("LLM detect", "Finds ads in chunk", None, "warning", "Paid"),
        ("Stream preview", "Encodes cut audio", "Held HTTP tails file", "success", None),
    ]
    cw, gap = 196, 28
    for i, (title, l1, l2, tone, tag) in enumerate(steps):
        sx = 42 + i * (cw + gap)
        sy = b2y + 42
        c.card(sx, sy, cw, 78, accent=tone)
        c.text(sx + 16, sy + 26, title, size=14, weight=600)
        c.text(sx + 16, sy + 46, l1, size=12.5, fill=t["mutedFg"])
        if tag:
            c.badge(sx + 16, sy + 52, tag, tone=tone)
        elif l2:
            c.text(sx + 16, sy + 64, l2, size=12, fill=t["mutedFg"])
        if i < 3:
            c.arrow(sx + cw, sy + 39, sx + cw + gap, sy + 39, tone="muted")

    c.card(42, b2y + 134, 876, 38, fill=t["subCard"], stroke=t["border"], r=6)
    c.badge(54, b2y + 142, "Pacing", tone="neutral")
    c.text(124, b2y + 157.5,
           "Remains at most 600 seconds ahead (wakes within 300 seconds); settles after 120 seconds with no listener.",
           size=12.5, fill=t["cardFg"])

    c.arrow(176, b2y + b2h, 176, 394, tone="purple")
    c.text(190, 379, "Stream completes or settles", size=12, fill=t["purpleOnTint"], weight=500)

    # Band 3: After stream finishes or settles
    b3y = 394
    c.tinted_card(M, b3y, 304, 144, tone="purple", alpha=0.12)
    c.eyebrow(42, b3y + 24, "3. After stream", tone="purple")
    c.text(42, b3y + 52, "Streamed", size=16, fill=t["purpleOnTint"], weight=600)
    c.badge(M + 304 - 16, b3y + 36, "Provisional", tone="purple", align="right")
    for i, ln in enumerate((
        "Preview remains playable.",
        "Detected ads are provisional;",
        "corrections unlock after full run.",
    )):
        c.text(42, b3y + 78 + i * 20, ln, size=12.5, fill=t["cardFg"])

    # Fork from Streamed to Follow-up enabled / disabled
    fx = 356
    c.path(f"M {M + 304} {b3y + 72} L {fx} {b3y + 72}", tone="muted")
    c.path(f"M {fx} {b3y + 33} L {fx} {b3y + 111}", tone="muted")
    c.arrow(fx, b3y + 33, 384, b3y + 33, tone="primary")
    c.arrow(fx, b3y + 111, 384, b3y + 111, tone="muted")

    c.card(384, b3y, 552, 66, accent="primary")
    c.text(402, b3y + 27, "Full process after a stream", size=14.5, weight=600)
    c.badge(W - M - 14, b3y + 12, "Default: on", tone="primary", align="right")
    c.text(402, b3y + 49, "Queues the normal pipeline; final audio replaces preview (swept after 48 hours).",
           size=12.5, fill=t["mutedFg"])

    c.card(384, b3y + 78, 552, 66, accent=t["mutedFg"])
    c.text(402, b3y + 105, "Follow-up disabled", size=14.5, weight=600)
    c.badge(W - M - 14, b3y + 90, "Global or per feed", tone="neutral", align="right")
    c.text(402, b3y + 127, "Retains preview as the episode; failed streams still queue a normal run.",
           size=12.5, fill=t["mutedFg"])

    c.callout(M, 558, 448, [
        "Skips fingerprints, text patterns, validator, reviewer, leveling,",
        "verify pass, and chapters. Preview and full run both call the LLM.",
    ], tone="warning", badge="What the preview skips", min_h=88)
    c.callout(488, 558, 448, [
        "Disable reverse-proxy buffering. Not used for YouTube, pass-through,",
        "Culvert, cue-only, skip-detection, or LLM-disabled feeds.",
    ], tone="neutral", badge="Proxy and eligibility", min_h=88)
    return c.render()


# ====================================================================
# Diagram 4: The standard pipeline
# ====================================================================
def d_pipeline(t):
    row, gap, gg = 58, 12, 30
    gx, gw, sx, sw = M, 628, M + 14, 600
    groups = [
        ("Fetch and transcribe", [
            ("01", "Download", "Fetch the published audio file", None, "primary"),
            ("02", "Transcribe", "Convert speech to timestamped text", "Slowest step", "neutral"),
        ]),
        ("Gather evidence, in parallel", [
            [
                ("03", "Second download", "Copies differ where ads sit", "Per feed", "neutral"),
                ("04", "Audio analysis", "Loudness jumps and cue sounds", None, "primary"),
            ],
        ]),
        ("Decide and cut", [
            ("05", "Detect ads", "Fingerprints and scripts first, then the model reads", "Paid", "warning"),
            ("06", "Validate", "Confidence, length, position, and past corrections", "Free", "success"),
            ("07", "Boundary review", "Second opinion on each cut's edges", "Paid, opt-in", "warning"),
            ("08", "Cut audio", "Remove or replace accepted spans", "Audio edit", "destructive"),
        ]),
        ("Check and publish", [
            ("09", "Verify pass", "Re-read the cut file for missed ads", "Paid, per feed", "warning"),
            ("10", "Transcript and chapters", "Rebuilt against the shorter timeline", "Paid", "warning"),
            ("11", "Publish feed", "Rewritten RSS points to the processed file", "Published", "success"),
        ]),
    ]
    heights = [38 + len(items) * row + (len(items) - 1) * gap + 14 for _, items in groups]
    legend_h = 40
    total_h = 20 + legend_h + 16 + sum(heights) + gg * 3 + 20
    c = Canvas(t, W, total_h, "The standard processing pipeline")

    # Top legend strip so stripe and badge colors decode immediately.
    c.card(M, 20, INNER, legend_h)
    c.eyebrow(40, 44.5, "Legend")
    lx = 112
    for label, tone in (
        ("Core step", "primary"),
        ("Free check or done", "success"),
        ("Paid LLM call", "warning"),
        ("Audio edit", "destructive"),
        ("Per feed or slower", "neutral"),
    ):
        lx += c.badge(lx, 29, label, tone=tone) + 10

    def stage(x, y, w, num, name, desc, tag, tone, top_badge=False):
        stripe = t["mutedFg"] if tone == "neutral" else t[tone]
        c.card(x, y, w, row, accent=stripe)
        c.step_chip(x + 16, y + 10, num, tone=tone)
        c.text(x + 50, y + 25.5, name, size=14.5, weight=600)
        c.text(x + 50, y + 44, desc, size=12.5, fill=t["mutedFg"])
        if tag:
            by = y + 10 if top_badge else y + 18
            c.badge(x + w - 14, by, tag, tone=tone, align="right")

    y = 20 + legend_h + 16
    tops = []
    stage_ys = {}
    for title, items in groups:
        h = heights[len(tops)]
        tops.append((y, h))
        c.card(gx, y, gw, h, fill=t["groupBg"], stroke=t["border"])
        c.eyebrow(gx + 16, y + 24, title)
        sy = y + 38
        for it in items:
            if isinstance(it, list):
                hw = (sw - 14) // 2
                stage(sx, sy, hw, *it[0], top_badge=True)
                stage(sx + hw + 14, sy, hw, *it[1], top_badge=True)
                stage_ys[it[0][0]] = sy + row / 2
            else:
                stage(sx, sy, sw, *it)
                stage_ys[it[0]] = sy + row / 2
            sy += row + gap
        y += h + gg

    mid_x = gx + gw // 2
    inter_labels = ["Transcript ready", "Hints and signals", "Cut file"]
    for gi in range(3):
        yb = tops[gi][0] + tops[gi][1]
        c.arrow(mid_x, yb, mid_x, yb + gg, tone="muted")
        c.text(mid_x + 12, yb + gg / 2 + 4, inter_labels[gi], size=12, fill=t["mutedFg"])

    for gi, (_, items) in enumerate(groups):
        y0 = tops[gi][0] + 38
        for k in range(len(items) - 1):
            ya = y0 + k * (row + gap) + row
            c.arrow(mid_x, ya, mid_x, ya + gap, tone="muted")

    # Right callout rail anchored directly to the stages it explains.
    rx, rw = gx + gw + 24, INNER - gw - 24
    notes = [
        ("02", "neutral", "Chunked", [
            "Long episodes transcribe in chunks.",
            "The next chunk prepares while",
            "the GPU works.",
        ]),
        ("05", "warning", "Paid steps", [
            "Amber stages make an LLM call.",
            "A hosted Whisper API bills as well;",
            "a local GPU costs only time.",
        ]),
        ("09", "neutral", "Verify pass", [
            "Re-transcribes the cut file in",
            "chunks the same way.",
        ]),
    ]
    for st_num, tone, badge, lines in notes:
        anchor_y = stage_ys[st_num]
        ny = round(anchor_y - 36)
        c.callout(rx, ny, rw, lines, tone=tone, badge=badge)
        c.path(f"M {gx + gw} {anchor_y:.1f} L {rx} {anchor_y:.1f}", tone="muted", dash="4 4")
    return c.render()


# ====================================================================
# Diagram 5: Evidence into the gate
# ====================================================================
def d_gate(t):
    c = Canvas(t, W, 542, "Five evidence sources and five outcomes")
    cw, gap = 172, 13
    c.eyebrow(M, 34, "Evidence")
    ev = [
        ("Acoustic match", "Clip seen before", "success", "Free"),
        ("Known script", "Wording learned", "success", "Free"),
        ("Copies differ", "Two fetches differ", "success", "Free"),
        ("Model reads it", "Judges the words", "warning", "Paid"),
        ("Audio signals", "Loudness and cues", "success", "Free"),
    ]
    xs = [M + i * (cw + gap) for i in range(5)]
    for x, (title, sub, tone, tag) in zip(xs, ev):
        c.tinted_card(x, 46, cw, 92, tone=tone, alpha=0.10)
        c.badge(x + 14, 58, tag, tone=tone)
        c.text(x + 14, 102, title, size=14, weight=600)
        c.text(x + 14, 122, sub, size=12, fill=t["mutedFg"])

    # Clean orthogonal bus converging 5 sources into 1 arrow.
    bus_in = 164
    for x in xs:
        c.path(f"M {x + cw / 2:.1f} 138 L {x + cw / 2:.1f} {bus_in}", tone="muted")
    c.path(f"M {xs[0] + cw / 2:.1f} {bus_in} L {xs[-1] + cw / 2:.1f} {bus_in}", tone="muted")
    c.arrow(480, bus_in, 480, 194, tone="primary")

    c.tinted_card(320, 194, 320, 74, tone="primary", alpha=0.14)
    c.text(480, 224, "Decision gate", size=16, fill=t["primaryOnTint"], weight=600, anchor="middle")
    c.text(480, 246, "Cuts at 80% confidence by default", size=12.5, fill=t["cardFg"], anchor="middle")

    c.callout(M, 188, 276, [
        "Free sources run first and go into",
        "the model prompt as hints.",
    ], tone="success", badge="Before the model", min_h=82)
    c.callout(660, 188, 276, [
        "Audio signals promote or extend",
        "a cut after detection runs.",
    ], tone="neutral", badge="After detection", min_h=82)

    # Orthogonal fanout from Decision gate to 5 outcomes.
    bus_out = 290
    c.path(f"M 480 268 L 480 {bus_out}", tone="muted")
    c.path(f"M {xs[0] + cw / 2:.1f} {bus_out} L {xs[-1] + cw / 2:.1f} {bus_out}", tone="muted")
    for x in xs:
        c.arrow(x + cw / 2, bus_out, x + cw / 2, 332, tone="muted")

    c.eyebrow(M, 318, "Outcomes")
    outcomes = [
        ("Cut", "Removed from audio", "destructive"),
        ("Beep", "Tone, same runtime", "blue"),
        ("Keep", "Left in by policy", "success"),
        ("Hold", "Needs review", "warning"),
        ("Reject", "Logged with reason", "neutral"),
    ]
    for x, (title, sub, tone) in zip(xs, outcomes):
        stripe = t["mutedFg"] if tone == "neutral" else t[tone]
        title_col = t["cardFg"] if tone == "neutral" else t[f"{tone}OnTint"]
        c.card(x, 332, cw, 82, accent=stripe, accent_side="top")
        c.text(x + 14, 368, title, size=15, fill=title_col, weight=600)
        c.text(x + 14, 390, sub, size=12.5, fill=t["mutedFg"])

    c.eyebrow(M, 454, "Resulting audio")
    c.ribbon(M, 466, INNER, [
        (6, "gone", "Cut"),
        (18, "show", "Show"),
        (7, "beep", "Beep"),
        (16, "show", "Show"),
        (10, "keep", "Kept intro"),
        (23, "show", "Show"),
        (6, "gone", "Cut"),
    ], h=34)
    return c.render()


# ====================================================================
# Diagram 6: Processing modes
# ====================================================================
def d_modes(t):
    modes = [
        ("Standard", "Find ads and cut them out", None, "neutral", [
            (7, "gone", "Ad"), (26, "show", "Show"), (11, "gone", "Ad"),
            (34, "show", "Show"), (8, "gone", "Ad"),
        ]),
        ("Keep content only", "Mark show content, remove everything else", "Experimental", "warning", [
            (7, "gone", ""), (26, "keep", "Marked show"), (11, "gone", ""),
            (34, "keep", "Marked show"), (8, "gone", ""),
        ]),
        ("Cue-only", "Cut on cue pairs and saved patterns, no LLM", "Experimental", "warning", [
            (12, "show", "Show"), (15, "gone", "Cue span"), (38, "show", "Show"),
            (15, "gone", "Cue span"), (16, "show", "Show"),
        ]),
        ("Skip ad detection", "Transcript and chapters only, nothing cut", None, "neutral", [
            (100, "show", "Full episode, transcript and chapters added"),
        ]),
        ("Pass-through", "No ad removal (may still transcode)", "Also per episode", "primary", [
            (100, "show", "Full episode, no ad cuts"),
        ]),
    ]
    row, gap = 72, 10
    y0 = 52
    note_y = y0 + len(modes) * (row + gap) + 8
    total_h = note_y + 104 + 20
    c = Canvas(t, W, total_h, "The five per-feed processing modes")

    c.eyebrow(40, 34, "Mode (one per feed)")
    c.eyebrow(454, 34, "Audio produced")
    # Compact right-aligned ribbon key.
    rx = W - 24
    rx -= c.badge(rx, 18, "Removed", tone="neutral", align="right") + 8
    rx -= c.badge(rx, 18, "Marked show", tone="success", align="right") + 8
    c.badge(rx, 18, "Show kept", tone="primary", align="right")

    y = y0
    for name, desc, flag, flag_tone, segs in modes:
        c.card(M, y, INNER, row)
        c.text(42, y + 30, name, size=15, weight=600)
        c.text(42, y + 51, desc, size=12.5, fill=t["mutedFg"])
        if flag:
            bx = 42 + round(text_w(name, 15, 600)) + 10
            c.badge(bx, y + 14, flag, tone=flag_tone)
        c.ribbon(454, y + 20, 464, segs, h=32)
        y += row + gap

    c.callout(M, note_y, 448, [
        "Changing the mode preserves the published address.",
        "Single episodes can also override to pass-through.",
    ], tone="primary", badge="Per feed", min_h=102)
    c.callout(488, note_y, 448, [
        "Falls back to standard unless marked content covers at least",
        "55%, no cut exceeds 7 minutes or 25%, and all windows return",
        "labeled.",
    ], tone="warning", badge="Keep content safety net", min_h=102)
    return c.render()


# ====================================================================
# Diagram 7: Re-run entry points
# ====================================================================
def d_rerun(t):
    steps = ["Download", "Transcribe", "Detect", "Validate", "Cut", "Publish"]
    modes = [
        ("Reprocess", "Routine full run",
         ["reuse", "run", "run", "run", "run", "run"], None, "neutral"),
        ("Full reprocess", "Asks the model with a clean slate",
         ["reuse", "run", "run", "run", "run", "run"], "Ignores learned patterns", "warning"),
        ("Re-detect ads", "Iterate on a model or setting",
         ["reuse", "reuse", "run", "run", "run", "run"], "Requires saved transcript", "neutral"),
        ("Recut audio", "After editing markers by hand",
         ["reuse", "reuse", "skip", "skip", "run", "run"], "No model call", "success"),
    ]
    head_h, row_h = 62, 86
    tbl_h = head_h + len(modes) * row_h
    note_y = 20 + tbl_h + 18
    total_h = note_y + 104 + 20
    c = Canvas(t, W, total_h, "Where each re-run mode enters the pipeline")

    sx, cw, cg = 420, 78, 6
    # Single tableCard with tableHead strip, matching UI-CONTRACT tableStyles.
    c.card(M, 20, INNER, tbl_h)
    cid = c._next_clip(M, 20, INNER, tbl_h, 8)
    c.o.append(
        f'<rect x="{M}" y="20" width="{INNER}" height="{head_h}" '
        f'fill="{t["subCard"]}" clip-path="url(#{cid})"/>'
    )
    c.rule(M, 20 + head_h, M + INNER)
    c.eyebrow(42, 56, "Re-run mode")

    groups = [("Audio and transcript", 0, 1), ("Analysis", 2, 3), ("Edit and serve", 4, 5)]
    for gname, a, b in groups:
        gx = sx + a * (cw + cg)
        gw = (b - a + 1) * cw + (b - a) * cg
        c.eyebrow(gx + gw / 2, 39, gname, anchor="middle")
        c.rule(gx + 4, 46, gx + gw - 4, color=t["border"])
    for i, st in enumerate(steps):
        c.text(sx + i * (cw + cg) + cw / 2, 68, st, size=12, fill=t["mutedFg"],
               weight=500, anchor="middle")

    y = 20 + head_h
    for idx, (name, desc, states, flag, flag_tone) in enumerate(modes):
        if idx > 0:
            c.rule(M, y, M + INNER)
        if flag:
            c.text(42, y + 26, name, size=15, weight=600)
            c.text(42, y + 45, desc, size=12.5, fill=t["mutedFg"])
            c.badge(42, y + 54, flag, tone=flag_tone)
        else:
            c.text(42, y + 36, name, size=15, weight=600)
            c.text(42, y + 56, desc, size=12.5, fill=t["mutedFg"])

        for i, st in enumerate(states):
            x = sx + i * (cw + cg)
            py = y + 28
            if st == "run":
                c.tinted_card(x, py, cw, 30, tone="primary", alpha=0.18, r=5)
                c.text(x + cw / 2, py + 19.5, "Runs", size=12,
                       fill=t["primaryOnTint"], weight=600, anchor="middle")
            elif st == "reuse":
                c.card(x, py, cw, 30, fill=t["muted"], stroke=t["border"], r=5)
                c.text(x + cw / 2, py + 19.5, "Reused", size=12,
                       fill=t["secondaryFg"], weight=500, anchor="middle")
            else:
                c.card(x, py, cw, 30, fill=t["card"], stroke=t["border"], r=5, dash="4 3")
                c.text(x + cw / 2, py + 19.5, "Skipped", size=12,
                       fill=t["mutedFg"], weight=400, anchor="middle")
        y += row_h

    nw, ng = 293, 16
    c.callout(M, note_y, nw, [
        "MinusPod retains each episode's",
        "original audio, so a correction",
        "only recuts.",
    ], tone="primary", badge="Original kept")
    c.callout(M + nw + ng, note_y, nw, [
        "Reprocess and Full reprocess",
        "transcribe again and replace the",
        "saved transcript once done.",
    ], tone="neutral", badge="Fresh transcript")
    c.callout(M + 2 * (nw + ng), note_y, nw + 1, [
        "Re-detect ads reuses the saved",
        "transcript and skips episodes",
        "that have none.",
    ], tone="neutral", badge="Requires transcript")
    return c.render()


# ====================================================================
# Diagram 8: Learning loop
# ====================================================================
def d_learn(t):
    c = Canvas(t, W, 448, "How detection gets cheaper over time")
    c.eyebrow(M, 34, "The loop")
    steps = [
        ("Ad detected and cut", "By any detection source", None),
        ("Pattern stored", "Automatic, no manual step", None),
        ("Corrections refine it", "Confirm, adjust, or reject", None),
        ("Matched free", "Next time, before the model", "success"),
    ]
    cw, gap = 204, 32
    xs = [M + i * (cw + gap) for i in range(4)]
    for i, (x, (title, sub, tone)) in enumerate(zip(xs, steps)):
        if tone:
            c.tinted_card(x, 46, cw, 74, tone=tone, alpha=0.14)
            tcol = t[f"{tone}OnTint"]
        else:
            c.card(x, 46, cw, 74)
            tcol = t["cardFg"]
        c.text(x + 14, 75, title, size=14, fill=tcol, weight=600)
        c.text(x + 14, 97, sub, size=12, fill=t["mutedFg"])
        if i < 3:
            c.arrow(x + cw, 83, x + cw + gap, 83, tone="muted")

    # Smooth return arc anchored at card centers rather than extreme canvas corners.
    x_end = xs[3] + cw / 2
    x_start = xs[0] + cw / 2
    c.path(
        f"M {x_end:.1f} 120 L {x_end:.1f} 144 Q {x_end:.1f} 156 {x_end - 12:.1f} 156 "
        f"L {x_start + 12:.1f} 156 Q {x_start:.1f} 156 {x_start:.1f} 144 L {x_start:.1f} 120",
        tone="primary", dash="5 4", arrow_end=True,
    )
    c.pill_label(480, 156, "Next episode starts with the pattern already known", tone="primary")

    c.eyebrow(M, 204, "Patterns widen as they prove out")
    scopes = [
        ("This show", "Where it was first seen", 0.08),
        ("This network", "Same publisher, other shows", 0.14),
        ("Everywhere", "National sponsors", 0.20),
    ]
    sw, sgap = 264, 60
    for i, (title, sub, alpha) in enumerate(scopes):
        x = M + i * (sw + sgap)
        c.tinted_card(x, 218, sw, 66, tone="primary", alpha=alpha)
        c.text(x + 16, 245, title, size=14.5, fill=t["primaryOnTint"], weight=600)
        c.text(x + 16, 266, sub, size=12.5, fill=t["cardFg"])
        if i < 2:
            c.arrow(x + sw, 251, x + sw + sgap, 251, tone="primary")
            c.text(x + sw + sgap / 2, 241, "Proven", size=12,
                   fill=t["mutedFg"], anchor="middle")

    nw, ng = 293, 16
    c.callout(M, 314, nw, [
        "Every pattern tracks its own",
        "confirmation and false-positive",
        "counts.",
    ], tone="primary", badge="Per pattern")
    c.callout(M + nw + ng, 314, nw, [
        "Created or confirmed patterns cut",
        "by default. Auto-learned patterns",
        "follow feed category actions.",
    ], tone="neutral", badge="What cuts")
    c.callout(M + 2 * (nw + ng), 314, nw + 1, [
        "Community sync is opt-in both",
        "ways. Nothing local publishes",
        "unless you submit it.",
    ], tone="success", badge="Sharing")
    return c.render()


# ====================================================================
# Diagram 9: Failure handling
# ====================================================================
def d_fail(t):
    c = Canvas(t, W, 430, "What happens when a stage fails")
    c.eyebrow(M, 34, "What goes wrong")
    c.eyebrow(372, 34, "What MinusPod does")

    rows = [
        ("Model call fails", "Detection stage", "warning", "Then",
         "Publishes free-evidence cuts, flags the episode,", "and queues one retry.", "Degraded", "warning"),
        ("Endpoint offline", "Model endpoint unreachable", "purple", "If enabled",
         "Offline queue parks the episode and re-queues it", "once the endpoint returns.", "Queued (offline)", "purple"),
        ("Uncertain cut", "Validator is unsure", "warning", "Instead",
         "Holds the span rather than cutting it.", "Approving recuts from the original audio.", "Needs review", "warning"),
    ]
    y = 48
    for title, sub, tone, conn, line1, line2, status, st_tone in rows:
        c.tinted_card(M, y, 272, 74, tone=tone, alpha=0.12)
        c.text(40, y + 30, title, size=14.5, fill=t[f"{tone}OnTint"], weight=600)
        c.text(40, y + 51, sub, size=12.5, fill=t["cardFg"])

        c.arrow(M + 272, y + 37, 372, y + 37, tone=tone)
        c.text(334, y + 27, conn, size=12, fill=t["mutedFg"], anchor="middle")

        c.card(372, y, 564, 74, accent=st_tone)
        c.text(390, y + 30, line1, size=13, fill=t["cardFg"])
        c.text(390, y + 50, line2, size=13, fill=t["cardFg"])
        c.badge(372 + 564 - 14, y + 26, status, tone=st_tone, align="right")
        y += 86

    c.callout(M, y + 8, 448, [
        "Nothing fails silently. With no free evidence to fall back on,",
        "or a bad API key, the run fails and waits on the episode page.",
    ], tone="destructive", badge="Hard failure")
    c.callout(488, y + 8, 448, [
        "The offline queue is disabled by default. Without it, an",
        "unreachable endpoint retries and then gives up.",
    ], tone="purple", badge="Offline queue")
    return c.render()


# ====================================================================
# Diagram 10: System One scoring
# ====================================================================
def d_systemone(t):
    c = Canvas(t, W, 842, "One detection window sent to System One as batched yes or no questions")

    # Band 1: Transcript windows
    c.card(M, 20, INNER, 174)
    c.eyebrow(40, 44, "1. Transcript windows")
    c.badge(W - 40, 28, "Overlap scored twice", tone="warning", align="right")
    c.card(40, 56, 880, 26, fill=t["subCard"], stroke=t["border"], r=5)
    c.text(480, 73.5, "Full episode transcript", size=12, fill=t["mutedFg"],
           weight=500, anchor="middle")

    # Window 1 and Window 2 with clean vertical space for the overlap pill.
    c.tinted_card(40, 94, 468, 28, tone="primary", alpha=0.16, r=5)
    c.text(240, 112.5, "Window 1 (window size)", size=12, fill=t["primaryOnTint"],
           weight=600, anchor="middle")
    c.tinted_card(412, 150, 468, 28, tone="primary", alpha=0.16, r=5)
    c.text(680, 168.5, "Window 2", size=12, fill=t["primaryOnTint"],
           weight=600, anchor="middle")
    c.o.append(
        f'<rect x="412" y="90" width="96" height="92" rx="5" '
        f'fill="{t["warning"]}" fill-opacity="0.16" '
        f'stroke="{t["warning"]}" stroke-width="1.5" stroke-dasharray="4 3"/>'
    )
    c.pill_label(460, 138.5, "Overlap", tone="warning", bg=t["card"])

    c.arrow(240, 194, 240, 226, tone="primary")
    c.text(254, 215, "One window becomes one logical request", size=12,
           fill=t["primaryOnTint"], weight=500)

    # Band 2 left: One window, batched requests
    b2y, b2h = 226, 456
    c.card(M, b2y, 566, b2h, fill=t["groupBg"], stroke=t["border"])
    c.eyebrow(40, b2y + 24, "2. One window, batched requests")

    c.tinted_card(40, b2y + 36, 534, 62, tone="primary", alpha=0.14)
    c.text(56, b2y + 61, "Shared state: entire window transcript", size=14,
           fill=t["primaryOnTint"], weight=600)
    c.badge(560, b2y + 44, "L0001 ... L0148", tone="primary", align="right")
    c.text(56, b2y + 83, "Sent as shared context with every batch in this window",
           size=12.5, fill=t["cardFg"])

    c.badge(78, b2y + 108, "Questions per request", tone="warning")
    c.text(236, b2y + 123.5, "Splits lines into batches with the same state",
           size=12, fill=t["mutedFg"])

    c.path(f"M 54 {b2y + 98} L 54 {b2y + 308}", tone="muted")
    c.arrow(54, b2y + 190, 72, b2y + 190, tone="muted")
    c.arrow(54, b2y + 308, 72, b2y + 308, tone="muted")

    batches = [
        (b2y + 140, "Batch 1", (37, 38, 39)),
        (b2y + 258, "Batch 2", (40, 41, 148)),
    ]
    for by, bname, lines in batches:
        c.card(72, by, 502, 106)
        c.eyebrow(88, by + 20, bname)
        c.eyebrow(262, by + 20, "One question per segment")
        c.tinted_card(88, by + 30, 158, 64, tone="primary", alpha=0.12, r=6)
        c.text(102, by + 51, "State copy", size=13, fill=t["primaryOnTint"], weight=600)
        c.text(102, by + 70, "L0001 ... L0148", size=12, fill=t["cardFg"])
        c.text(102, by + 86, "Entire window", size=12, fill=t["mutedFg"])
        for i, n in enumerate(lines):
            qy = by + 28 + i * 24
            c.card(262, qy, 296, 21, fill=t["subCard"], stroke=t["border"], r=4)
            c.text(274, qy + 14.5, f"Is line {n} advertising?", size=12, fill=t["cardFg"])

    c.callout(40, b2y + 374, 534, [
        "Oversized windows split before sending; a context",
        "overflow retries at half size.",
    ], tone="warning", badge="Prompt token budget", min_h=72)

    # Band 2 right: Server prefill
    c.card(626, b2y, 310, b2h, fill=t["groupBg"], stroke=t["border"])
    c.eyebrow(642, b2y + 24, "3. Server prefill")

    c.callout(642, b2y + 36, 278, [
        "Servers without prompt-cache",
        "reuse prefill the entire window",
        "for every batch.",
    ], tone="warning", badge="No prompt cache")

    for by, bname in ((b2y + 140, "batch 1"), (b2y + 258, "batch 2")):
        c.arrow(590, by + 52, 642, by + 52, tone="muted")
        c.card(642, by + 16, 278, 72)
        c.text(658, by + 44, "Prefill: entire window", size=14, weight=600)
        c.text(658, by + 65, f"Window plus questions of {bname}", size=12.5, fill=t["mutedFg"])

    # Clean orthogonal route from Server prefill into Decision gate on the left.
    rail_y = b2y + b2h + 22
    b3y = rail_y + 24
    c.path(f"M 781 {b2y + b2h} L 781 {rail_y} L 185 {rail_y}", tone="primary")
    c.arrow(185, rail_y, 185, b3y, tone="primary")
    c.pill_label(480, rail_y, "Yes or no answers per line", tone="primary")

    # Band 3: Decision gate -> 3 roomy outcome cards
    c.card(M, b3y, INNER, 96)
    c.tinted_card(40, b3y + 16, 290, 64, tone="primary", alpha=0.14)
    c.text(185, b3y + 42, "Decision gate", size=15.5, fill=t["primaryOnTint"], weight=600, anchor="middle")
    c.text(185, b3y + 63, "Cuts at 80% confidence by default", size=12.5, fill=t["cardFg"], anchor="middle")

    c.arrow(330, b3y + 48, 376, b3y + 48, tone="primary")

    outcomes = [
        ("Cut", "Removed from audio", "destructive"),
        ("Hold", "Needs review", "warning"),
        ("Keep", "Left in by policy", "success"),
    ]
    for i, (title, sub, tone) in enumerate(outcomes):
        ox = 376 + i * 184
        c.card(ox, b3y + 16, 172, 64, fill=t["subCard"], accent=tone, accent_side="top")
        c.text(ox + 14, b3y + 44, title, size=14.5, fill=t[f"{tone}OnTint"], weight=600)
        c.text(ox + 14, b3y + 65, sub, size=12, fill=t["mutedFg"])
    return c.render()


# ====================================================================
# Diagram 11: YouTube pipeline
# ====================================================================
def d_youtube(t):
    c = Canvas(t, W, 856, "The YouTube pipeline: discovery, SponsorBlock gate, early pattern pass, cutting, and serving")

    # Band 1: Discovery -> Serving + Background pass
    c.eyebrow(M, 32, "1. Discovery")
    c.eyebrow(366, 32, "2. Serving")
    c.eyebrow(706, 32, "Background pass")

    c.card(M, 42, 310, 122)
    c.text(40, 68, "Discovery", size=15, weight=600)
    c.text(40, 88, "Playlist, channel, or video on refresh", size=12.5, fill=t["mutedFg"])
    bw = c.badge(40, 98, "Data API key", tone="primary")
    c.badge(40 + bw + 8, 98, "yt-dlp", tone="neutral")
    c.text(40, 145, "Private and deleted entries hidden", size=12, fill=t["mutedFg"])

    c.arrow(334, 103, 366, 103, tone="muted")

    c.card(366, 42, 316, 122)
    c.text(382, 68, "Serving", size=15, weight=600)
    for i, ln in enumerate((
        "Feed lists every discovered episode",
        "First play starts processing",
        "App is told to retry until ready",
    )):
        c.text(382, 92 + i * 20, ln, size=12.5, fill=t["mutedFg"])

    c.card(706, 42, 230, 122, fill=t["subCard"], stroke=t["border"], dash="5 4")
    c.text(722, 68, "Metadata backfill", size=14.5, weight=600)
    for i, ln in enumerate((
        "Fills descriptions and exact",
        "publish times, 10 per pass,",
        "without downloading.",
    )):
        c.text(722, 92 + i * 20, ln, size=12, fill=t["mutedFg"])

    c.arrow(524, 164, 524, 198, tone="primary")
    c.text(538, 186, "Unprocessed episode played", size=12, fill=t["mutedFg"])

    # Band 2: SponsorBlock gate (with early pattern pass on first miss)
    gy, gh = 198, 366
    c.tinted_card(M, gy, INNER, gh, tone="primary", alpha=0.06)
    c.eyebrow(42, gy + 24, "3. SponsorBlock gate", tone="primary")

    c.card(42, gy + 44, 166, 68)
    c.text(58, gy + 72, "Processing delay", size=14, weight=600)
    c.text(58, gy + 93, "Before first probe", size=12, fill=t["mutedFg"])

    c.arrow(208, gy + 78, 238, gy + 78, tone="muted")

    c.tinted_card(238, gy + 44, 196, 68, tone="primary", alpha=0.14)
    c.text(254, gy + 72, "Probe N times", size=14.5, fill=t["primaryOnTint"], weight=600)
    c.text(254, gy + 93, "At the probe interval", size=12.5, fill=t["cardFg"])

    c.callout(42, gy + 150, 392, [
        "Waits are held, no probe attempt is counted,",
        "and other feeds continue running.",
    ], tone="warning", badge="SponsorBlock unreachable")
    c.arrow(336, gy + 150, 336, gy + 114, tone="warning", dash="4 4")

    # Orthogonal 3-way fork from Probe N times
    fx = 454
    c.path(f"M 434 {gy + 78} L {fx} {gy + 78}", tone="muted")
    c.path(f"M {fx} {gy + 58} L {fx} {gy + 268}", tone="muted")
    c.arrow(fx, gy + 58, 474, gy + 58, tone="success")
    c.arrow(fx, gy + 146, 474, gy + 146, tone="teal")
    c.arrow(fx, gy + 268, 474, gy + 268, tone="muted")

    c.tinted_card(474, gy + 28, 212, 60, tone="success", alpha=0.14)
    c.text(490, gy + 54, "Marks found", size=14.5, fill=t["successOnTint"], weight=600)
    c.text(490, gy + 74, "First probe that finds them", size=12, fill=t["cardFg"])

    c.tinted_card(474, gy + 104, 444, 84, tone="teal", alpha=0.12)
    c.text(490, gy + 130, "First miss: early pattern pass", size=14, fill=t["tealOnTint"], weight=600)
    c.badge(904, gy + 114, "Known ads only (default: on)", tone="teal", align="right")
    c.text(490, gy + 154, "Cuts saved patterns only (no LLM) and publishes immediately.", size=12, fill=t["cardFg"])
    c.text(490, gy + 173, "Probes continue; later marks or LLM fallback replace it.", size=12, fill=t["cardFg"])

    c.card(474, gy + 238, 206, 60)
    c.text(490, gy + 264, "None after last probe", size=13.5, weight=600)
    c.text(490, gy + 284, "Marks may appear later", size=12, fill=t["mutedFg"])

    # Fork from None after last probe -> LLM fallback / Watch window
    fx2 = 696
    c.path(f"M 680 {gy + 268} L {fx2} {gy + 268}", tone="muted")
    c.path(f"M {fx2} {gy + 234} L {fx2} {gy + 314}", tone="muted")
    c.arrow(fx2, gy + 234, 714, gy + 234, tone="warning")
    c.arrow(fx2, gy + 314, 714, gy + 314, tone="purple")

    c.tinted_card(714, gy + 204, 204, 60, tone="warning", alpha=0.12)
    c.text(730, gy + 230, "LLM fallback", size=14, fill=t["warningOnTint"], weight=600)
    c.text(730, gy + 250, "Fallback enabled", size=12, fill=t["cardFg"])

    c.tinted_card(714, gy + 278, 204, 72, tone="purple", alpha=0.12)
    c.text(730, gy + 302, "Watch window", size=14, fill=t["purpleOnTint"], weight=600)
    c.text(730, gy + 322, "Fallback disabled: re-check", size=12, fill=t["cardFg"])
    c.text(730, gy + 339, "to ceiling, then LLM or uncut", size=12, fill=t["cardFg"])

    # Route gate exit straight into 4. Cutting (left card of Band 3).
    by = 608
    c.arrow(176, gy + gh, 176, by, tone="primary")
    c.text(190, gy + gh + 26, "Queued for cutting (or replacement)", size=12,
           fill=t["primaryOnTint"], weight=500)

    # Band 3: Cutting -> Transcript and chapters -> Served cut
    c.card(M, by, 304, 120, accent="destructive")
    c.text(42, by + 28, "4. Cutting", size=15, weight=600)
    c.text(42, by + 50, "Marks cut as given", size=12.5, fill=t["mutedFg"])
    c.text(42, by + 69, "Learned patterns always run", size=12.5, fill=t["mutedFg"])
    c.badge(42, by + 84, "Pass 1 LLM on top, per feed", tone="warning")

    c.arrow(328, by + 60, 362, by + 60, tone="muted")

    c.card(362, by, 292, 120, accent="primary")
    c.text(380, by + 28, "5. Transcript and chapters", size=14.5, weight=600)
    for i, ln in enumerate((
        "Captions become the transcript",
        "Whisper skipped when available",
        "Creator chapters reused",
    )):
        c.text(380, by + 52 + i * 20, ln, size=12.5, fill=t["mutedFg"])

    c.arrow(654, by + 60, 688, by + 60, tone="primary")

    c.tinted_card(688, by, 248, 120, tone="success", alpha=0.14)
    c.text(706, by + 44, "6. Served cut", size=16, fill=t["successOnTint"], weight=600)
    c.text(706, by + 68, "Published to the feed and", size=12.5, fill=t["cardFg"])
    c.text(706, by + 87, "episode page.", size=12.5, fill=t["cardFg"])

    c.callout(M, 748, 448, [
        "If marks change during the watch window, MinusPod",
        "recuts from the retained original.",
    ], tone="warning", badge="Watch-window recut", min_h=84)
    c.callout(488, 748, 448, [
        "Rate marks or submit new ones to SponsorBlock",
        "manually from the episode page.",
    ], tone="neutral", badge="SponsorBlock feedback", min_h=84)
    return c.render()


# ====================================================================
# Shared AdSieve and Culvert diagrams (960px + index.css parity)
# ====================================================================
def d_adsieve_overview(t):
    c = Canvas(t, W, 492, "Instances share patterns with the AdSieve server and sync them back; local patterns remain on each instance")
    c.eyebrow(M, 34, "MinusPod instances")
    c.eyebrow(576, 34, "AdSieve server")

    for i, name in enumerate(("Your instance", "Another instance", "Another instance")):
        y = 48 + i * 108
        c.card(M, y, 384, 94)
        c.text(40, y + 26, name, size=14, weight=600)
        c.tinted_card(40, y + 38, 170, 44, tone="success", alpha=0.12, r=6)
        c.text(50, y + 56, "Local patterns", size=12, fill=t["successOnTint"], weight=600)
        c.text(50, y + 73, "Remain on instance", size=12, fill=t["cardFg"])
        c.tinted_card(222, y + 38, 170, 44, tone="primary", alpha=0.12, r=6)
        c.text(232, y + 56, "AdSieve patterns", size=12, fill=t["primaryOnTint"], weight=600)
        c.text(232, y + 73, "Synced copies", size=12, fill=t["cardFg"])

    c.tinted_card(576, 48, 360, 310, tone="primary", alpha=0.06)
    c.text(596, 78, "Shared catalog", size=16, fill=t["primaryOnTint"], weight=600)
    c.text(596, 99, "Open source, no accounts (Beta)", size=12.5, fill=t["mutedFg"])
    for i, (a, b) in enumerate((
        ("Checks and moderation", "Gated, then moderated"),
        ("Published patterns", "Text, sponsor, category, tier"),
        ("Votes and strikes", "Bad patterns are removed"),
    )):
        y = 118 + i * 78
        c.card(596, y, 320, 64)
        c.text(612, y + 27, a, size=14, weight=600)
        c.text(612, y + 47, b, size=12.5, fill=t["mutedFg"])

    c.arrow(408, 142, 576, 142, tone="primary")
    c.text(492, 130, "Share after approval", size=12, fill=t["primaryOnTint"],
           weight=500, anchor="middle")
    c.badge(492 + round(text_w("Receive and contribute", 12, 500) + 18) // 2, 154,
            "Receive and contribute", tone="primary", align="right")

    c.arrow(576, 260, 408, 260, tone="muted")
    c.text(492, 248, "Sync as AdSieve patterns", size=12, fill=t["mutedFg"], anchor="middle")
    c.badge(492 + round(text_w("Daily or weekly", 12, 500) + 18) // 2, 274,
            "Daily or weekly", tone="neutral", align="right")

    c.callout(M, 384, INNER, [
        "Local patterns are never merged with AdSieve patterns; sync never edits them.",
        "Feed names, feed URLs, and episode IDs are never sent.",
    ], tone="success", badge="Local stays local")
    return c.render()


def _step_card(c, t, x, y, w, h, num, name, desc, tag, tone):
    stripe = t["mutedFg"] if tone == "neutral" else t[tone]
    c.card(x, y, w, h, accent=stripe)
    c.step_chip(x + 16, y + 14, num, tone=tone)
    c.badge(x + w - 14, y + 14, tag, tone=tone, align="right")
    c.text(x + 16, y + 58, name, size=14.5, weight=600)
    for k, ln in enumerate(desc):
        c.text(x + 16, y + 78 + k * 18, ln, size=12, fill=t["mutedFg"])


def d_adsieve_share(t):
    c = Canvas(t, W, 488, "The path of one pattern from your instance to published on AdSieve")
    groups = [
        ("On your instance", 20, (
            ("01", "Readiness check", ("Quality rules, read only,", "sends nothing"), "Local", "primary"),
            ("02", "Tier choice", ("Narrowest tier that fits", "is preselected"), "Local", "primary"),
            ("03", "You approve", ("Confirm each pattern,", "then press Send"), "Send queue", "purple"),
        )),
        ("On the AdSieve server", 214, (
            ("04", "Gates", ("Shape, text rules,", "duplicates, sponsor"), "Server", "neutral"),
            ("05", "Published", ("Live immediately; other", "instances sync it"), "Live", "success"),
            ("06", "Moderation", ("Votes (3 strikes) or admin", "remove it later"), "Community", "warning"),
        )),
    ]
    cw, gap = 276, 26
    for title, gy, items in groups:
        c.card(M, gy, INNER, 156, fill=t["groupBg"], stroke=t["border"])
        c.eyebrow(40, gy + 24, title)
        for i, (num, name, desc, tag, tone) in enumerate(items):
            x = 40 + i * (cw + gap)
            _step_card(c, t, x, gy + 38, cw, 104, num, name, desc, tag, tone)
            if i < 2:
                c.arrow(x + cw, gy + 90, x + cw + gap, gy + 90, tone="muted")

    c.arrow(480, 176, 480, 214, tone="primary")
    c.text(494, 199, "Background sender", size=12, fill=t["primaryOnTint"], weight=600)

    c.callout(M, 386, 448, [
        "Requires Receive and contribute. Approved patterns wait",
        "in the send queue and are delivered one at a time.",
    ], tone="primary", badge="Sending", min_h=84)
    c.callout(488, 386, 448, [
        "A rejected pattern returns with its reasons.",
        "There is no approval queue before publishing.",
    ], tone="neutral", badge="On the server", min_h=84)
    return c.render()


def d_adsieve_sync(t):
    c = Canvas(t, W, 468, "How an AdSieve change reaches an instance, with the saved copy and restore")
    c.eyebrow(M, 34, "One sync")
    steps = [
        ("01", "Fetch changes", ("Delta or full sync", "from the server"), "Sync", "primary"),
        ("02", "Local fence", ("Your own patterns", "are never edited"), "Protected", "success"),
        ("03", "Saved copy", ("Snapshot saved", "before any edit"), "Retains 3", "primary"),
        ("04", "Update copy", ("AdSieve patterns", "added or edited"), "Catalog", "neutral"),
        ("05", "Matching", ("Finds ads unless", "switch is off"), "Active", "success"),
    ]
    cw, gap = 166, 20
    xs = [M + i * (cw + gap) for i in range(5)]
    for i, (x, (num, name, desc, tag, tone)) in enumerate(zip(xs, steps)):
        _step_card(c, t, x, 46, cw, 126, num, name, desc, tag, tone)
        if i < 4:
            c.arrow(x + cw, 109, x + cw + gap, 109, tone="muted")

    c.eyebrow(M, 216, "Side path")
    c.tinted_card(320, 224, 340, 86, tone="primary", alpha=0.12)
    c.text(338, 250, "Restore", size=15, fill=t["primaryOnTint"], weight=600)
    c.badge(320 + 340 - 14, 234, "Sync history", tone="primary", align="right")
    c.text(338, 274, "Restores an earlier copy with the same IDs.", size=12.5, fill=t["cardFg"])
    c.text(338, 294, "The next sync starts from it.", size=12.5, fill=t["mutedFg"])

    x_saved = xs[2] + cw / 2
    c.arrow(x_saved - 30, 172, x_saved - 30, 224, tone="primary", dash="4 4")
    c.text(x_saved - 40, 202, "Read", size=12, fill=t["primaryOnTint"], anchor="end")
    c.arrow(x_saved + 30, 224, x_saved + 30, 172, tone="primary", dash="4 4")
    c.text(x_saved + 40, 202, "Write", size=12, fill=t["primaryOnTint"], anchor="start")

    c.callout(M, 336, 448, [
        "Disable Use AdSieve patterns to find ads and they remain,",
        "continue syncing, and are not used for matching.",
    ], tone="primary", badge="The switch", min_h=86)
    c.callout(488, 336, 448, [
        "Patterns protected from sync retain their text and",
        "continue matching when the switch is off.",
    ], tone="success", badge="Protected patterns", min_h=86)
    return c.render()


def d_adsieve_tiers(t):
    c = Canvas(t, W, 344, "The four sharing tiers, from one show to every instance")
    c.eyebrow(M, 34, "Narrowest")
    c.eyebrow(W - M, 34, "Widest", anchor="end")
    tiers = [
        ("Show", ("Intros, outros, recaps,", "self-promo, host reads"), "One show's feed", 0.06),
        ("Network", ("Patterns for one", "publisher's shows"), "That network's feeds", 0.11),
        ("Ad platform", ("Patterns for one ad", "insertion service"), "Feeds on that platform", 0.16),
        ("All", ("Sponsor reads that air", "on any show"), "Every instance", 0.21),
    ]
    cw, gap = 210, 24
    for i, (name, desc, reach, alpha) in enumerate(tiers):
        x = M + i * (cw + gap)
        c.tinted_card(x, 46, cw, 162, tone="primary", alpha=alpha)
        c.text(x + 16, 76, name, size=16, fill=t["primaryOnTint"], weight=600)
        for k, ln in enumerate(desc):
            c.text(x + 16, 102 + k * 19, ln, size=12.5, fill=t["cardFg"])
        c.rule(x + 16, 148, x + cw - 16, color=t["primary"])
        c.text(x + 16, 170, "Reaches", size=12, fill=t["mutedFg"], weight=500)
        c.text(x + 16, 190, reach, size=12.5, fill=t["primaryOnTint"], weight=500)
        if i < 3:
            c.arrow(x + cw, 127, x + cw + gap, 127, tone="primary")

    c.callout(M, 232, 448, [
        "The readiness check lists every tier a pattern can use",
        "and preselects the narrowest that fits.",
    ], tone="primary", badge="Narrowest first")
    c.callout(488, 232, 448, [
        "A feed with no source GUID has no show tier.",
        "Intros and outros can use only the show tier.",
    ], tone="warning", badge="Limits")
    return c.render()


def d_culvert_flow(t):
    c = Canvas(t, W, 396, "A podcast app requests a feed from the Culvert relay, which passes it down a connection MinusPod opened and returns the response")
    c.eyebrow(M, 34, "Podcast app")
    c.eyebrow(360, 34, "Culvert relay")
    c.eyebrow(712, 34, "Your network")

    c.card(M, 46, 196, 214)
    c.text(40, 76, "Podcast app", size=15, weight=600)
    c.text(40, 98, "Pocket Casts, Overcast,", size=12.5, fill=t["mutedFg"])
    c.text(40, 116, "Castro, and others", size=12.5, fill=t["mutedFg"])
    c.card(40, 146, 164, 94, fill=t["subCard"], stroke=t["border"], r=6)
    c.text(52, 172, "Uses relay URL", size=12.5, weight=600)
    c.text(52, 194, "Fetches RSS, audio,", size=12, fill=t["mutedFg"])
    c.text(52, 212, "art, and chapters.", size=12, fill=t["mutedFg"])

    c.tinted_card(360, 46, 212, 214, tone="primary", alpha=0.06)
    c.text(376, 76, "Relay server", size=15.5, fill=t["primaryOnTint"], weight=600)
    c.text(376, 97, "culvert.minuspod.app", size=12, fill=t["mutedFg"])
    for i, (a, b) in enumerate((
        ("Checks address", "Rejects unknown tokens"),
        ("Passes through", "Keeps no feed or audio"),
    )):
        y = 114 + i * 70
        c.card(376, y, 180, 58)
        c.text(390, y + 24, a, size=13.5, weight=600)
        c.text(390, y + 44, b, size=12, fill=t["mutedFg"])

    c.card(712, 46, 224, 214)
    c.text(728, 76, "Your MinusPod", size=15, weight=600)
    c.tinted_card(728, 96, 192, 66, tone="success", alpha=0.12, r=6)
    c.text(740, 118, "Feeds and episodes", size=12.5, fill=t["successOnTint"], weight=600)
    c.text(740, 138, "Audio, art, transcripts,", size=12, fill=t["cardFg"])
    c.text(740, 154, "and chapters", size=12, fill=t["cardFg"])

    c.card(728, 174, 192, 68, fill=t["muted"], stroke=t["border"], r=6)
    c.o.append(
        f'<rect x="728" y="174" width="192" height="68" rx="6" fill="url(#hatchq)"/>'
    )
    c.text(740, 197, "Web UI and API", size=12.5, fill=t["secondaryFg"], weight=600)
    c.text(740, 217, "Never reachable via", size=12, fill=t["secondaryFg"])
    c.text(740, 233, "the relay", size=12, fill=t["secondaryFg"])

    # Step 1: outbound connection
    c.arrow(712, 134, 572, 134, tone="primary")
    c.text(642, 108, "1. Opens outbound", size=12, fill=t["primaryOnTint"], weight=500, anchor="middle")
    c.text(642, 123, "connection", size=12, fill=t["primaryOnTint"], weight=500, anchor="middle")
    # Step 2: app requests feed
    c.arrow(220, 134, 360, 134, tone="muted")
    c.text(290, 108, "2. Requests feed", size=12, fill=t["mutedFg"], anchor="middle")
    c.text(290, 123, "or episode", size=12, fill=t["mutedFg"], anchor="middle")
    # Step 3: forwards request
    c.arrow(572, 212, 712, 212, tone="muted")
    c.text(642, 186, "3. Forwards request", size=12, fill=t["mutedFg"], anchor="middle")
    c.text(642, 201, "over connection", size=12, fill=t["mutedFg"], anchor="middle")
    # Step 4: returns response
    c.arrow(360, 212, 220, 212, tone="muted")
    c.text(290, 186, "4. Returns", size=12, fill=t["mutedFg"], anchor="middle")
    c.text(290, 201, "MinusPod response", size=12, fill=t["mutedFg"], anchor="middle")

    c.callout(M, 282, INNER, [
        "Nothing connects into your network. MinusPod makes the only connection, outward.",
        "When your server is off, the relay has nothing to serve.",
    ], tone="success", badge="No open port")
    return c.render()


DIAGRAMS = [
    ("wf-overview", d_hero),
    ("wf-arrival", d_arrive),
    ("wf-pool", d_pool),
    ("wf-streaming", d_streaming),
    ("wf-pipeline", d_pipeline),
    ("wf-detection", d_gate),
    ("wf-modes", d_modes),
    ("wf-rerun", d_rerun),
    ("wf-learning", d_learn),
    ("wf-failure", d_fail),
    ("wf-systemone", d_systemone),
    ("wf-youtube", d_youtube),
    ("adsieve-overview", d_adsieve_overview),
    ("adsieve-share", d_adsieve_share),
    ("adsieve-sync", d_adsieve_sync),
    ("adsieve-tiers", d_adsieve_tiers),
    ("culvert-flow", d_culvert_flow),
]


if __name__ == "__main__":
    out_dir = ROOT / "docs" / "images"
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, fn in DIAGRAMS:
        for suffix, tokens in (("light", LIGHT), ("dark", DARK)):
            path = out_dir / f"{name}-{suffix}.svg"
            path.write_text(fn(tokens), encoding="utf-8")
            print(os.path.relpath(path, ROOT))
