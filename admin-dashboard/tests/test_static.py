from pathlib import Path

import pytest

import server


@pytest.fixture
def site(make_dashboard, tmp_path):
    root = tmp_path / "static"
    (root / "js").mkdir(parents=True)
    (root / "index.html").write_text("<h1>hi</h1>")
    (root / "js" / "app.js").write_text("1")
    (root / "style.css").write_text("a{}")
    (root / "logo.svg").write_text("<svg/>")
    (root / ".hidden").write_text("x")
    (tmp_path / "secret.txt").write_text("top secret")
    (root / "link").symlink_to(tmp_path / "secret.txt")
    return make_dashboard(static_dir=root)


@pytest.mark.parametrize(
    "path,ctype",
    [
        ("/", "text/html; charset=utf-8"),
        ("/index.html", "text/html; charset=utf-8"),
        ("/js/app.js", "text/javascript; charset=utf-8"),
        ("/style.css", "text/css; charset=utf-8"),
        ("/logo.svg", "image/svg+xml"),
    ],
)
def test_content_types(site, path, ctype):
    r = site.call("GET", path, cookie=None)
    assert r.status == 200 and r.headers["content-type"] == ctype


def test_security_headers_everywhere(site):
    for path in ("/", "/healthz", "/missing", "/api/session", "/api/settings"):
        h = site.call("GET", path, cookie=None).headers
        assert h["content-security-policy"] == server.CSP
        assert h["x-content-type-options"] == "nosniff"
        assert h["referrer-policy"] == "no-referrer"
        assert h["x-frame-options"] == "DENY"
    assert site.call("GET", "/api/session", cookie=None).headers["cache-control"] == "no-store"
    assert site.call("GET", "/api/settings", cookie=None).headers["cache-control"] == "no-store"


def test_csp_exact(site):
    csp = site.call("GET", "/", cookie=None).headers["content-security-policy"]
    assert csp == (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )


@pytest.mark.parametrize(
    "path",
    [
        "/js/",
        "/js",
        "/../secret.txt",
        "/%2e%2e/secret.txt",
        "/js/%2e%2e/%2e%2e/secret.txt",
        "/..%2fsecret.txt",
        "/%2fetc/passwd",
        "//etc/passwd",
        "/js//app.js",
        "/.hidden",
        "/link",
        "/missing.js",
        "/%5c..%5csecret.txt",
        "/index.html%00.js",
    ],
)
def test_traversal_and_listing_blocked(site, path):
    r = site.call("GET", path, cookie=None)
    assert r.status == 404
    assert b"top secret" not in r.body


def test_static_rejects_writes(site):
    assert site.call("POST", "/index.html", cookie=None).status == 405


REAL_STATIC = Path(__file__).resolve().parents[1] / "static"


def test_bundled_font_and_images_are_served(make_dashboard):
    d = make_dashboard(static_dir=REAL_STATIC)
    for name, ctype in [
        ("/fonts/roboto-latin-400-normal.woff2", "font/woff2"),
        ("/fonts/LICENSE.txt", "text/plain; charset=utf-8"),
        ("/img/logo.svg", "image/svg+xml"),
        ("/img/culvert-dark.svg", "image/svg+xml"),
        ("/favicon.svg", "image/svg+xml"),
        ("/img/admin-logo.svg", "image/svg+xml"),
        ("/img/admin-logo-192.png", "image/png"),
        ("/img/admin-logo-512.png", "image/png"),
        ("/apple-touch-icon.png", "image/png"),
    ]:
        r = d.call("GET", name, cookie=None)
        assert r.status == 200 and r.headers["content-type"] == ctype, name


def test_svgs_carry_nothing_the_csp_would_block():
    for svg in REAL_STATIC.rglob("*.svg"):
        text = svg.read_text().lower()
        for banned in ("<script", "<style", "style=", "href=", "<image", "data:", "onload"):
            assert banned not in text, f"{svg.name}: {banned}"
