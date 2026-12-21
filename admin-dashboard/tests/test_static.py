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
