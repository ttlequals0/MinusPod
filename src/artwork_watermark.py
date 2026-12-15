"""Composite the MinusPod badge onto podcast cover art.

Used when the global ``artwork_watermark_enabled`` setting is on so the served feed's cover art is
visually distinct from the original in a podcast app (issue #420). The badge is the MinusPod
waveform mark on a dark rounded chip with a solid hulu-green ring and a tight neon glow, so it
stays visible on light, dark, and busy covers (replaced a black drop shadow that vanished on
black art, issue #514). Shapes render supersampled and are LANCZOS-downscaled for smooth edges.
"""
import hashlib
import logging
import os
import warnings
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from config import PROCESSING_MODE_PASSTHROUGH

logger = logging.getLogger(__name__)

# Bump only for a code-only rendering change to the badge (chip color, layout) that does not swap
# the asset file (an asset swap is picked up by badge_fingerprint()). Both feed cover_badge_salt(),
# which storage folds into the cover-art URL cache-bust token so apps re-fetch a changed badge.
BADGE_REVISION = 2

# Repo/app root: src/artwork_watermark.py -> parents[1]. In the container that
# is /app, where the built frontend lives under static/ui.
_ROOT = Path(__file__).resolve().parents[1]

# Chip occupies this fraction of the cover's shorter side; padding is this
# fraction of the cover width, in from the chosen corner's edges.
BADGE_SCALE = 0.18
BADGE_PADDING = 0.05

# Corner the badge sits in (issue #600): the fixed bottom-right placement
# covered network logos on some shows. First entry is the default.
BADGE_POSITIONS = ('bottom-right', 'bottom-left', 'top-right', 'top-left')
DEFAULT_BADGE_POSITION = BADGE_POSITIONS[0]

# Chip look. The waveform mark sits on a near-black rounded square with a
# hairline hulu-green ring; a soft green halo lifts it off the cover on both
# light and black art. Fractions are of the chip side unless noted.
HULU_GREEN = (28, 231, 131)         # #1CE783
CHIP_FILL = (15, 16, 22, 255)       # near-black backing
PASSTHROUGH_WHITE = (235, 236, 240)  # near-white ring and halo of the pass-through badge
RADIUS_FRAC = 0.26                  # corner radius
INNER_FRAC = 0.72                   # waveform size inside the chip
RING_FRAC = 0.03                    # ring width
# The glow hugs the ring: full saturation but tight, so it reads as a neon edge on dark art without
# smearing a gray-green plate across light art. The margin must swallow the Gaussian tail (expand +
# ~3x blur) or the glow hard-clips into a visible square seam at the layer edge.
HALO_MARGIN_FRAC = 0.20             # layer padding around the chip for the halo
HALO_EXPAND_FRAC = 0.02             # halo rect extends past the chip edge
HALO_BLUR_FRAC = 0.05               # halo blur radius
HALO_ALPHA = 255


@dataclass(frozen=True)
class BadgeVariant:
    """Badge look: ring and halo colour, and whether the icon is desaturated."""
    key: str
    accent: tuple[int, int, int]
    grayscale: bool


STANDARD_VARIANT = BadgeVariant('standard', HULU_GREEN, False)
PASSTHROUGH_VARIANT = BadgeVariant('passthrough', PASSTHROUGH_WHITE, True)


def badge_variant_for_mode(mode: str | None) -> BadgeVariant:
    """Pass-through feeds get the grayscale badge; every other mode keeps the standard one."""
    return PASSTHROUGH_VARIANT if mode == PROCESSING_MODE_PASSTHROUGH else STANDARD_VARIANT


def _grayscale_icon(icon: Image.Image) -> Image.Image:
    """Desaturate the icon, keep its alpha, stretch contrast so the bars stay light on the chip."""
    r, g, b, a = icon.split()
    lum = ImageOps.autocontrast(Image.merge('RGB', (r, g, b)).convert('L'), cutoff=1)
    return Image.merge('RGBA', (lum, lum, lum, a))


def badge_path() -> Path | None:
    """First existing badge file: env override, the built static asset (runtime),
    then the frontend source (dev/tests). None if none exist."""
    for candidate in (
        os.environ.get('MINUSPOD_WATERMARK_BADGE'),
        _ROOT / 'static' / 'ui' / 'icon-512.png',
        _ROOT / 'frontend' / 'public' / 'icon-512.png',
    ):
        if candidate:
            path = Path(candidate)
            if path.is_file():
                return path
    return None


_BADGE_FINGERPRINT: str | None = None


def badge_fingerprint() -> str:
    """Short content hash of the active badge asset, memoized for the process.

    Folded into cover_badge_salt() so swapping the badge image (new build or MINUSPOD_WATERMARK_BADGE
    override) shifts every feed's artwork URL without a BADGE_REVISION bump. Empty when no badge asset.
    """
    global _BADGE_FINGERPRINT
    if _BADGE_FINGERPRINT is None:
        path = badge_path()
        try:
            _BADGE_FINGERPRINT = hashlib.md5(
                path.read_bytes(), usedforsecurity=False).hexdigest()[:8] if path else ''
        except OSError:
            _BADGE_FINGERPRINT = ''
    return _BADGE_FINGERPRINT


def normalize_badge_position(position: str | None) -> str:
    """Configured corner, falling back to the default on an unknown value."""
    return position if position in BADGE_POSITIONS else DEFAULT_BADGE_POSITION


def cover_badge_salt(position: str | None = DEFAULT_BADGE_POSITION,
                     variant: BadgeVariant = STANDARD_VARIANT) -> str:
    """Badge-identity salt for the cover-art cache-bust token; the standard variant adds no suffix, so cached URLs stay valid."""
    salt = f"{BADGE_REVISION}:{badge_fingerprint()}:{normalize_badge_position(position)}"
    return salt if variant.key == STANDARD_VARIANT.key else f"{salt}:{variant.key}"


# Covers declaring more pixels than this are never decoded (thumbnails and badge alike).
COVER_MAX_DECODE_PIXELS = 8192 * 8192
# Longest side the badge is composited at; bounds the supersampled badge canvases.
BADGE_COVER_MAX_SIDE = 3000


class CoverTooLargeError(ValueError):
    """A cover declares more pixels than the decode cap, so it is not decoded."""


def check_decode_cap(img: Image.Image, cap: int = COVER_MAX_DECODE_PIXELS) -> None:
    """Raise CoverTooLargeError when the opened (not yet decoded) image exceeds the pixel cap."""
    width, height = img.size
    if width * height > cap:
        raise CoverTooLargeError(f"{width}x{height} exceeds the decode cap")


# Shape drawing is not antialiased in PIL; render the badge at this factor and
# LANCZOS-downscale so the ring and chip corners come out smooth.
SUPERSAMPLE = 4


def _build_badge(chip_side: int, waveform: Image.Image,
                 variant: BadgeVariant = STANDARD_VARIANT) -> tuple[Image.Image, int]:
    """Render the badge: halo, near-black rounded chip with a hairline ring, waveform centered.

    Returns the RGBA layer and the margin between layer edge and visible chip, so the caller can keep
    the chip's inset constant though the layer is larger for the halo."""
    margin = max(1, int(chip_side * HALO_MARGIN_FRAC))
    ss = SUPERSAMPLE
    side = chip_side * ss
    canvas = (chip_side + margin * 2) * ss
    radius = int(side * RADIUS_FRAC)
    chip_box = (margin * ss, margin * ss, margin * ss + side, margin * ss + side)

    halo = Image.new('RGBA', (canvas, canvas), (0, 0, 0, 0))
    expand = max(1, int(side * HALO_EXPAND_FRAC))
    ImageDraw.Draw(halo).rounded_rectangle(
        (chip_box[0] - expand, chip_box[1] - expand,
         chip_box[2] + expand, chip_box[3] + expand),
        radius=radius + expand, fill=(*variant.accent, HALO_ALPHA))
    # The blurred halo is the base layer; the chip and mark composite on top.
    layer = halo.filter(ImageFilter.GaussianBlur(max(1, int(side * HALO_BLUR_FRAC))))

    chip = Image.new('RGBA', (canvas, canvas), (0, 0, 0, 0))
    ImageDraw.Draw(chip).rounded_rectangle(
        chip_box, radius=radius, fill=CHIP_FILL,
        outline=(*variant.accent, 255), width=max(1, int(side * RING_FRAC)))
    layer.alpha_composite(chip)

    inner = max(1, int(side * INNER_FRAC))
    mark = (_grayscale_icon(waveform) if variant.grayscale else waveform).resize((inner, inner), Image.LANCZOS)
    pos = margin * ss + (side - inner) // 2
    layer.alpha_composite(mark, (pos, pos))

    layer = layer.resize((canvas // ss, canvas // ss), Image.LANCZOS)
    return layer, margin


def composite_watermark(base_bytes: bytes,
                        position: str | None = DEFAULT_BADGE_POSITION,
                        variant: BadgeVariant = STANDARD_VARIANT) -> bytes | None:
    """Overlay the badge on one corner of the cover. Returns JPEG bytes, or None
    if the badge is unavailable or compositing fails (callers fall back to the
    unmodified cover). An unknown position renders bottom-right."""
    vertical, _, horizontal = normalize_badge_position(position).partition('-')
    badge_file = badge_path()
    if not badge_file:
        logger.warning("watermark_badge_missing")
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(BytesIO(base_bytes)) as base_img:
                check_decode_cap(base_img)
                # The JPEG output has no alpha; dropping the key avoids Pillow's byte-transparency warning.
                base_img.info.pop('transparency', None)
                if base_img.format == 'JPEG':
                    base_img.draft('RGB', (BADGE_COVER_MAX_SIDE, BADGE_COVER_MAX_SIDE))
                base_img.thumbnail((BADGE_COVER_MAX_SIDE, BADGE_COVER_MAX_SIDE), Image.LANCZOS)
                base = base_img.convert('RGB')
        with Image.open(badge_file) as badge_img:
            waveform = badge_img.convert('RGBA')

        w, h = base.size
        chip_side = max(1, int(min(w, h) * BADGE_SCALE))
        badge, margin = _build_badge(chip_side, waveform, variant)
        # Inset off the shorter side so a wide or tall cover keeps a square
        # corner inset; a width-derived pad pushed the badge off a banner.
        pad = int(min(w, h) * BADGE_PADDING)
        # Inset the visible chip by `pad`; the layer is larger by `margin` on every side (halo room), so
        # shift the paste out by that margin. Paste with the badge's own alpha as the mask: no RGBA
        # round-trip on the (opaque) cover, and the JPEG output needs RGB anyway.
        x = (max(0, w - chip_side - pad - margin) if horizontal == 'right'
             else max(0, pad - margin))
        y = (max(0, h - chip_side - pad - margin) if vertical == 'bottom'
             else max(0, pad - margin))
        base.paste(badge, (x, y), badge)

        out = BytesIO()
        base.save(out, format='JPEG', quality=90)
        return out.getvalue()
    except Exception as exc:  # noqa: BLE001 - any decode/encode failure -> fall back
        logger.warning("watermark_composite_failed err=%s", exc)
        return None
