"""Cover-art MinusPod badge overlay (issue #420): compositor, cached variant in Storage, RSS channel image."""
import hashlib
import io
import warnings

from PIL import Image

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('watermark_test_', reset_storage=True)

import storage as storage_mod
import artwork_watermark
from rss_parser import RSSParser

st = storage_mod.Storage()

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"


def _png(color=(255, 255, 255), size=(400, 400)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, 'PNG')
    return buf.getvalue()


def _region_mean(img, box):
    px = list(img.crop(box).getdata())
    return sum(sum(p) / 3 for p in px) / len(px)


# --- compositor -----------------------------------------------------------

def test_composite_outputs_jpeg_and_darkens_bottom_right():
    out = artwork_watermark.composite_watermark(_png())
    assert out is not None
    composed = Image.open(io.BytesIO(out))
    assert composed.format == 'JPEG'
    assert composed.size == (400, 400)

    composed = composed.convert('RGB')
    top_left = _region_mean(composed, (0, 0, 60, 60))
    bottom_right = _region_mean(composed, (315, 315, 380, 380))  # badge bounds
    assert top_left > 240                       # white cover left untouched
    assert bottom_right < top_left - 5          # badge darkened the corner


def test_composite_badge_has_solid_dark_backing():
    # Regression #420: the badge was thin pastel bars on transparent, invisible on dark/busy covers.
    # It now sits on a solid dark chip, which fills the corner of a white cover.
    out = artwork_watermark.composite_watermark(_png())  # white cover
    assert out is not None
    composed = Image.open(io.BytesIO(out)).convert('RGB')
    badge = composed.crop((300, 300, 392, 392))  # badge bounds, bottom-right
    lum = [sum(p) / 3 for p in badge.getdata()]
    dark_frac = sum(1 for v in lum if v < 80) / len(lum)
    assert dark_frac > 0.4                       # chip fill dominates the corner
    assert min(lum) < 40                         # the fill is genuinely dark


def test_composite_badge_visible_on_black_cover():
    # Issue #514: the near-black chip disappeared on black cover art. The
    # hulu-green halo behind the chip keeps the badge visible there.
    out = artwork_watermark.composite_watermark(_png(color=(0, 0, 0)))
    assert out is not None
    composed = Image.open(io.BytesIO(out)).convert('RGB')
    badge = composed.crop((280, 280, 400, 400))  # badge corner incl. halo
    px = list(badge.getdata())
    # Thresholds calibrated to the deliberately soft glow (HALO_ALPHA 150);
    # the old black drop shadow scores 0 here.
    green = sum(1 for r, g, b in px if g > 40 and g > r + 15 and g > b + 15)
    assert green / len(px) > 0.03                # the halo reads as green
    top_left = _region_mean(composed, (0, 0, 60, 60))
    assert top_left < 10                         # black cover left untouched


def test_composite_places_badge_in_the_requested_corner():
    # Issue #600: the badge corner is configurable so it can be moved off a
    # network logo. Each value must darken its own quadrant and leave the rest
    # of the white cover untouched.
    quadrants = {
        'bottom-right': (200, 200, 400, 400),
        'bottom-left': (0, 200, 200, 400),
        'top-right': (200, 0, 400, 200),
        'top-left': (0, 0, 200, 200),
    }
    for position, box in quadrants.items():
        out = artwork_watermark.composite_watermark(_png(), position)
        assert out is not None
        composed = Image.open(io.BytesIO(out)).convert('RGB')
        lum = [sum(p) / 3 for p in composed.crop(box).getdata()]
        assert min(lum) < 40, position
        for other, other_box in quadrants.items():
            if other != position:
                assert _region_mean(composed, other_box) > 250, f"{position}/{other}"


def test_composite_falls_back_to_bottom_right_on_unknown_position():
    default = artwork_watermark.composite_watermark(_png())
    assert default is not None
    assert artwork_watermark.composite_watermark(_png(), 'sideways') == default
    assert artwork_watermark.composite_watermark(_png(), None) == default


def test_cover_badge_salt_tracks_the_position():
    default = artwork_watermark.cover_badge_salt()
    assert default == artwork_watermark.cover_badge_salt('bottom-right')
    assert artwork_watermark.cover_badge_salt('top-left') != default
    # An unknown value renders bottom-right, so its salt must match it too.
    assert artwork_watermark.cover_badge_salt('sideways') == default


def test_composite_returns_none_when_badge_missing(monkeypatch):
    monkeypatch.setattr(artwork_watermark, 'badge_path', lambda: None)
    assert artwork_watermark.composite_watermark(_png()) is None


# --- storage cache --------------------------------------------------------

def test_watermarked_artwork_is_generated_and_cached():
    slug = 'wm-feed'
    st.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    st.save_artwork(slug, _png(), 'image/png', 'https://example.com/art.png')

    result = st.get_watermarked_artwork(slug)
    assert result is not None
    data, content_type = result
    assert content_type == 'image/jpeg'
    assert Image.open(io.BytesIO(data)).format == 'JPEG'

    variant = st.get_podcast_dir(slug) / 'artwork-minuspod.jpg'
    assert variant.exists()
    # Second call serves the cached bytes unchanged.
    assert st.get_watermarked_artwork(slug)[0] == data


def test_saving_new_artwork_invalidates_the_watermark_cache():
    slug = 'wm-invalidate'
    st.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    st.save_artwork(slug, _png(), 'image/png', 'https://example.com/art.png')
    st.get_watermarked_artwork(slug)
    variant = st.get_podcast_dir(slug) / 'artwork-minuspod.jpg'
    assert variant.exists()

    st.save_artwork(slug, _png((0, 0, 0)), 'image/png', 'https://example.com/art2.png')
    assert not variant.exists()


def test_badge_revision_bump_invalidates_cached_variant(monkeypatch):
    # Mtimes alone miss a BADGE_REVISION bump (issue #514 shipped a new render
    # of the same asset file): the salt sidecar must force a recomposite so the
    # new-look badge is what the cache-busted URL serves.
    slug = 'wm-revision'
    st.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    st.save_artwork(slug, _png(), 'image/png', 'https://example.com/art.png')
    st.get_watermarked_artwork(slug)
    podcast_dir = st.get_podcast_dir(slug)
    variant = podcast_dir / 'artwork-minuspod.jpg'
    assert not st._watermark_variant_stale(podcast_dir, variant, artwork_watermark.STANDARD_VARIANT)

    import storage as storage_module
    monkeypatch.setattr(storage_module, 'cover_badge_salt',
                        lambda position=None, variant=None: '999:changed')
    assert st._watermark_variant_stale(podcast_dir, variant, artwork_watermark.STANDARD_VARIANT)

    st.get_watermarked_artwork(slug)  # recomposites, rewrites the sidecar
    assert (podcast_dir / 'artwork-minuspod.salt').read_text() == '999:changed'
    assert not st._watermark_variant_stale(podcast_dir, variant, artwork_watermark.STANDARD_VARIANT)


def test_position_change_recomposites_cached_variant():
    # Issue #600: the position is part of the badge identity, so flipping the
    # setting must invalidate the cached variant instead of serving the badge
    # in the old corner from cache.
    slug = 'wm-position'
    st.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    st.save_artwork(slug, _png(), 'image/png', 'https://example.com/art.png')
    before = st.get_watermarked_artwork(slug)[0]
    podcast_dir = st.get_podcast_dir(slug)
    variant = podcast_dir / 'artwork-minuspod.jpg'

    try:
        st.db.set_setting('artwork_badge_position', 'top-left', is_default=False)
        assert st._watermark_variant_stale(podcast_dir, variant, artwork_watermark.STANDARD_VARIANT)
        after = st.get_watermarked_artwork(slug)[0]
        assert after != before
        assert (podcast_dir / 'artwork-minuspod.salt').read_text().endswith(':top-left')
        assert not st._watermark_variant_stale(podcast_dir, variant, artwork_watermark.STANDARD_VARIANT)
    finally:
        st.db.set_setting('artwork_badge_position', 'bottom-right')


def test_badge_halo_fades_within_layer():
    # The glow must decay to ~nothing at the layer boundary or the paste edge
    # shows as a square seam around the badge on every cover.
    from PIL import Image as PILImage
    mark = PILImage.new('RGBA', (64, 64), (255, 0, 0, 255))
    for chip_side in (72, 18):
        layer, _ = artwork_watermark._build_badge(chip_side, mark)
        alpha = layer.getchannel('A')
        w, h = alpha.size
        ring = [alpha.getpixel((x, y)) for x in range(w) for y in (0, h - 1)]
        ring += [alpha.getpixel((x, y)) for y in range(h) for x in (0, w - 1)]
        assert max(ring) <= 8


def test_clear_watermark_cache_forces_recomposite():
    # Regression for issue #420: refreshing artwork must replace an existing
    # badge even when the source cover is unchanged (download_artwork no-ops on a
    # cache hit, so save_artwork never runs to drop the variant).
    slug = 'wm-recomposite'
    st.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    st.save_artwork(slug, _png(), 'image/png', 'https://example.com/art.png')
    st.get_watermarked_artwork(slug)
    variant = st.get_podcast_dir(slug) / 'artwork-minuspod.jpg'
    assert variant.exists()

    st.clear_watermark_cache(slug)
    assert not variant.exists()

    assert st.get_watermarked_artwork(slug) is not None
    assert variant.exists()


def test_get_watermarked_artwork_none_without_source():
    slug = 'wm-noart'
    st.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    assert st.get_watermarked_artwork(slug) is None
    assert st.has_artwork(slug) is False


# --- feed rewrite ---------------------------------------------------------

def _feed():
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="{ITUNES_NS}"
     xmlns:podcast="https://podcastindex.org/namespace/1.0">
  <channel>
    <title>Source Show</title>
    <link>https://example.com</link>
    <description>D</description>
    <language>en</language>
    <image>
      <url>https://example.com/art.png</url>
      <title>Source Show</title>
      <link>https://example.com</link>
    </image>
    <item>
      <title>Ep One</title>
      <enclosure url="https://example.com/ep.mp3" type="audio/mpeg"/>
      <guid>ep1</guid>
    </item>
  </channel>
</rss>"""


def _serve(slug, watermark):
    return RSSParser(base_url="https://mp.example.com").modify_feed(
        _feed(), slug, storage=st, watermark_artwork=watermark)


def test_feed_points_at_badge_endpoint_when_enabled_and_cached():
    slug = 'wm-served'
    st.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    st.save_artwork(slug, _png(), 'image/png', 'https://example.com/art.png')

    served = _serve(slug, watermark=True)
    token = st.artwork_version(slug)
    assert token
    # 2.32.5 invariant: the token is in the path and the URL ends in .jpg, so
    # Pocket Casts / Apple accept it (a ?v= query would be rejected).
    assert f'https://mp.example.com/{slug}/cover-minuspod-{token}.jpg' in served
    assert '?v=' not in served
    assert 'https://example.com/art.png' not in served


def test_feed_uses_upstream_art_when_disabled():
    slug = 'wm-served-off'
    st.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    st.save_artwork(slug, _png(), 'image/png', 'https://example.com/art.png')

    served = _serve(slug, watermark=False)
    assert 'https://example.com/art.png' in served
    assert 'cover-minuspod' not in served


def test_feed_falls_back_to_upstream_when_no_cached_art():
    slug = 'wm-served-noart'
    st.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)

    served = _serve(slug, watermark=True)
    assert 'https://example.com/art.png' in served
    assert 'cover-minuspod' not in served


def test_unknown_slug_probe_creates_no_directory():
    # A scanner probing cover art for a nonexistent feed must not create
    # a podcast directory on disk (it shows up as an orphan later).
    slug = 'probe-slug-never-added'
    assert st.get_watermarked_artwork(slug) is None
    assert st.get_artwork(slug) is None
    assert not (st.podcasts_dir / slug).exists()


def test_palette_cover_with_byte_transparency_composites_without_warning():
    buf = io.BytesIO()
    img = Image.new('P', (400, 400))
    img.putpalette([i % 256 for i in range(768)])
    img.save(buf, 'PNG', transparency=bytes([0, 128, 255, 10]))
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        out = artwork_watermark.composite_watermark(buf.getvalue())
    assert out is not None and out[:3] == b'\xff\xd8\xff'


def test_badge_stays_on_canvas_for_a_wide_cover():
    # A width-derived inset pushed the top corners off a banner-shaped cover.
    from PIL import Image as _Image
    wide = _png(size=(2000, 100))
    for position in artwork_watermark.BADGE_POSITIONS:
        out = artwork_watermark.composite_watermark(wide, position=position)
        assert out is not None
        img = _Image.open(io.BytesIO(out)).convert('L')
        dark = sum(1 for p in img.getdata() if p < 100)
        assert dark > 0, f"badge invisible at {position}"


# --- decode cap, bounded work, failure memo -------------------------------

def test_composite_rejects_cover_over_pixel_cap(monkeypatch):
    big = Image.new('L', (9000, 9000), 128)
    buf = io.BytesIO()
    big.save(buf, 'PNG', compress_level=9)
    assert len(buf.getvalue()) < 200_000
    built = []
    monkeypatch.setattr(artwork_watermark, '_build_badge',
                        lambda *a: built.append(a) or (_ for _ in ()).throw(AssertionError))
    assert artwork_watermark.composite_watermark(buf.getvalue()) is None
    assert not built


def test_composite_downscales_large_cover_before_badge(monkeypatch):
    sides = []
    real = artwork_watermark._build_badge

    def spy(chip_side, waveform, variant):
        sides.append(chip_side)
        return real(chip_side, waveform, variant)

    monkeypatch.setattr(artwork_watermark, '_build_badge', spy)
    out = artwork_watermark.composite_watermark(_png(size=(4000, 4000)))
    assert out is not None
    cap = artwork_watermark.BADGE_COVER_MAX_SIDE
    assert sides == [int(cap * artwork_watermark.BADGE_SCALE)]
    assert max(Image.open(io.BytesIO(out)).size) <= cap


def test_failed_composite_is_remembered_until_artwork_changes(monkeypatch):
    slug = 'wm-failure-memo'
    st.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    st.save_artwork(slug, _png()[:100], 'image/png', 'https://example.com/art.png')
    calls = []
    real = storage_mod.composite_watermark
    monkeypatch.setattr(storage_mod, 'composite_watermark',
                        lambda *a: calls.append(1) or real(*a))
    for _ in range(3):
        assert st.get_watermarked_artwork(slug) is None
    assert len(calls) == 1

    st.save_artwork(slug, _png(), 'image/png', 'https://example.com/art2.png')
    assert slug not in st._watermark_failures
    assert st.get_watermarked_artwork(slug) is not None
    assert len(calls) == 2
    assert (st.get_podcast_dir(slug) / 'artwork-minuspod.jpg').exists()


# --- pass-through variant (issue #1213) -----------------------------------

PASSTHROUGH = artwork_watermark.PASSTHROUGH_VARIANT
STANDARD = artwork_watermark.STANDARD_VARIANT


def _colored_icon() -> Image.Image:
    icon = Image.new('RGBA', (64, 64), (10, 200, 120, 255))
    for x in range(0, 64, 8):
        for y in range(20, 44):
            icon.putpixel((x, y), (240, 80, 200, 255))
    return icon


def test_standard_badge_layer_is_unchanged():
    # Golden hash of the pre-variant implementation's layer for a fixed icon.
    layer, margin = artwork_watermark._build_badge(100, _colored_icon())
    assert margin == 20
    assert hashlib.sha256(layer.tobytes()).hexdigest() == (
        '58ca8ab5d08ed57623e777b48eef9f43ab87bfc97bf2f5d0065cf23d0172a819')
    same, _ = artwork_watermark._build_badge(100, _colored_icon(), STANDARD)
    assert same.tobytes() == layer.tobytes()


def test_passthrough_badge_has_white_ring_and_gray_icon():
    layer, margin = artwork_watermark._build_badge(200, _colored_icon(), PASSTHROUGH)
    std, _ = artwork_watermark._build_badge(200, _colored_icon(), STANDARD)
    assert layer.tobytes() != std.tobytes()
    # Ring sits on the chip edge: sample the middle of the left edge.
    ring = layer.getpixel((margin + 2, margin + 100))
    assert min(ring[:3]) > 200 and abs(ring[0] - ring[2]) < 30
    std_ring = std.getpixel((margin + 2, margin + 100))
    assert std_ring[1] > std_ring[0] + 100          # standard stays green
    # Icon region (centre) carries no colour.
    centre = layer.crop((70, 70, 130, 130))
    # Bar edges blend with the slightly blue chip fill, so allow a few levels of spread.
    assert all(max(r, g, b) - min(r, g, b) <= 8 for r, g, b, a in centre.getdata() if a == 255)
    assert max(max(p[:3]) for p in centre.getdata()) > 100        # bars stay light


def test_passthrough_composite_differs_and_has_no_green_halo():
    std = artwork_watermark.composite_watermark(_png(color=(0, 0, 0)))
    pt = artwork_watermark.composite_watermark(_png(color=(0, 0, 0)), variant=PASSTHROUGH)
    assert std and pt and std != pt
    composed = Image.open(io.BytesIO(pt)).convert('RGB')
    px = list(composed.crop((280, 280, 400, 400)).getdata())
    assert not [p for p in px if p[1] > p[0] + 40 and p[1] > p[2] + 40]


def test_standard_salt_is_unchanged_and_variant_changes_it():
    base = f"{artwork_watermark.BADGE_REVISION}:{artwork_watermark.badge_fingerprint()}:top-left"
    assert artwork_watermark.cover_badge_salt('top-left') == base
    assert artwork_watermark.cover_badge_salt('top-left', STANDARD) == base
    assert artwork_watermark.cover_badge_salt('top-left', PASSTHROUGH) == f"{base}:passthrough"


def test_badge_variant_for_mode():
    f = artwork_watermark.badge_variant_for_mode
    assert f('passthrough') is PASSTHROUGH
    for mode in ('standard', 'skip_detection', 'keep_content', 'cue_only', None):
        assert f(mode) is STANDARD


def _seed_feed(slug):
    st.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    st.save_artwork(slug, _png((200, 30, 30)), 'image/png', 'https://example.com/art.png')


def test_storage_serves_variant_by_mode_and_regenerates_on_switch():
    slug = 'wm-mode-switch'
    _seed_feed(slug)
    standard = st.get_watermarked_artwork(slug)[0]
    token_standard = st.artwork_version(slug)
    podcast_dir = st.get_podcast_dir(slug)
    cache = podcast_dir / 'artwork-minuspod.jpg'
    mtime = cache.stat().st_mtime_ns

    st.db.update_podcast(slug, passthrough_enabled=1)
    token_pt = st.artwork_version(slug)
    assert token_pt != token_standard
    gray = st.get_watermarked_artwork(slug)[0]
    assert gray != standard
    assert (podcast_dir / 'artwork-minuspod.salt').read_text().endswith(':passthrough')
    assert cache.stat().st_mtime_ns != mtime

    st.db.update_podcast(slug, passthrough_enabled=0)
    assert st.artwork_version(slug) == token_standard
    assert st.get_watermarked_artwork(slug)[0] == standard


def test_standard_feed_cache_is_not_rewritten():
    slug = 'wm-standard-stable'
    _seed_feed(slug)
    st.get_watermarked_artwork(slug)
    cache = st.get_podcast_dir(slug) / 'artwork-minuspod.jpg'
    mtime = cache.stat().st_mtime_ns
    st.get_watermarked_artwork(slug)
    assert cache.stat().st_mtime_ns == mtime


def test_skip_detection_feed_keeps_the_standard_badge():
    slug = 'wm-skip-detection'
    _seed_feed(slug)
    before = st.artwork_version(slug)
    st.db.update_podcast(slug, skip_ad_detection=1)
    assert st.artwork_version(slug) == before
